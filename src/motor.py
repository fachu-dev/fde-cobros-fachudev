"""Contrato, validación y ejecución del motor de cobros."""

import argparse
import json
import logging
import sys
from collections.abc import Callable
from datetime import date
from enum import Enum
from pathlib import Path
from time import perf_counter

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, ValidationInfo, field_validator

if __package__:
    from .proveedor import MODELO, ErrorProveedor, RespuestaModelo, Uso, llamar_openai
else:
    from proveedor import MODELO, ErrorProveedor, RespuestaModelo, Uso, llamar_openai

PROMPT = Path(__file__).with_name("prompt.txt")
logger = logging.getLogger(__name__)
Llamada = Callable[[str, dict, dict], RespuestaModelo]


class Modalidad(str, Enum):
    mensual = "mensual"
    anual = "anual"
    incluido_en_mensual = "incluido_en_mensual"


class Decision(str, Enum):
    proponer_cargo = "proponer_cargo"
    incluido_en_abono = "incluido_en_abono"
    no_corresponde = "no_corresponde"
    requiere_revision = "requiere_revision"
    fuera_de_tema = "fuera_de_tema"


class Entrada(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    periodo: str = Field(pattern=r"^[1-9][0-9]{3}-(0[1-9]|1[0-2])$")
    modalidad_cobro: Modalidad
    consulta: str = Field(min_length=10, max_length=1500)
    nota: str | None = Field(default=None, max_length=1500)
    fecha_renovacion: date | None = None

    def datos_para_el_modelo(self) -> dict:
        datos = self.model_dump(mode="json")
        datos["renovacion_en_periodo"] = (
            self.fecha_renovacion.isoformat()[:7] == self.periodo
            if self.fecha_renovacion is not None and self.modalidad_cobro == Modalidad.anual
            else None
        )
        return datos


class Salida(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    decision: Decision
    motivo: str = Field(min_length=12, max_length=350)
    requiere_humano: StrictBool

    @field_validator("requiere_humano")
    @classmethod
    def validar_revision(cls, valor: bool, info: ValidationInfo) -> bool:
        decision = info.data.get("decision")
        if decision is not None and valor != (decision == Decision.requiere_revision):
            raise ValueError("La marca de revisión debe coincidir con la decisión.")
        return valor

    @field_validator("decision")
    @classmethod
    def validar_cargo(cls, valor: Decision, info: ValidationInfo) -> Decision:
        datos = info.context or {}
        if valor == Decision.proponer_cargo and (
            datos.get("modalidad_cobro") == Modalidad.incluido_en_mensual
            or (datos.get("modalidad_cobro") == Modalidad.anual
                and datos.get("renovacion_en_periodo") is not True)
        ):
            raise ValueError("El servicio no admite un cargo independiente en este período.")
        return valor


def campos_invalidos(error: ValidationError) -> list[dict]:
    # Se registran rutas y tipos. Las notas y la salida original quedan fuera del log.
    return [
        {"campo": ".".join(map(str, detalle["loc"])) or "$", "tipo": detalle["type"]}
        for detalle in error.errors(include_input=False, include_url=False, include_context=False)
    ]


def motor(entrada: Entrada, *, llamar: Llamada = llamar_openai) -> dict:
    inicio = perf_counter()
    datos = entrada.datos_para_el_modelo()
    prompt = PROMPT.read_text(encoding="utf-8")
    esquema = Salida.model_json_schema()
    usos: list[Uso | None] = []
    historial: list[dict] = []
    salida = None
    error = None

    for intento in (1, 2):
        instrucciones = prompt
        if historial:
            defecto = json.dumps(historial[-1]["campos"], ensure_ascii=False)
            instrucciones += f"\n\nCorregí estos incumplimientos del intento anterior: {defecto}."
        try:
            respuesta = llamar(instrucciones, datos, esquema)
        except ErrorProveedor as exc:
            if exc.hubo_llamada:
                usos.append(None)
            error = {"codigo": exc.codigo, "mensaje": str(exc)}
            logger.warning("Error del proveedor: %s", exc.codigo)
            break

        usos.append(respuesta.uso)
        if respuesta.rechazo:
            error = {"codigo": "rechazo_modelo", "mensaje": "El modelo rechazó la consulta."}
            break
        if respuesta.estado != "completed":
            campos = [{"campo": "$", "tipo": "respuesta_incompleta"}]
        else:
            try:
                salida = Salida.model_validate_json(respuesta.texto, context=datos)
            except ValidationError as exc:
                campos = campos_invalidos(exc)
            else:
                error = None
                break

        historial.append({"intento": intento, "campos": campos})
        logger.warning("Salida inválida en intento %d: %s", intento, campos)
        error = {
            "codigo": "salida_invalida",
            "mensaje": "La salida del modelo no superó la validación.",
            "campos": campos,
        }

    observados = [uso for uso in usos if uso is not None]
    uso_completo = bool(usos) and len(observados) == len(usos)
    tokens = (
        {"entrada": sum(uso.entrada for uso in observados),
         "salida": sum(uso.salida for uso in observados),
         "entrada_cacheada": sum(uso.entrada_cacheada for uso in observados)}
        if uso_completo else None
    )
    return {
        "ok": salida is not None,
        "modelo": MODELO,
        "salida": salida.model_dump(mode="json") if salida is not None else None,
        "error": error,
        "validaciones_fallidas": historial,
        "llamadas_api": len(usos),
        "tokens": tokens,
        "costo_usd": float(sum(uso.costo() for uso in observados)) if uso_completo else None,
        "latencia_ms": round((perf_counter() - inicio) * 1000, 1),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Clasificar una consulta de cobros de fachu.dev.")
    parser.add_argument("entrada", type=Path, help="Archivo JSON del contrato Entrada.")
    args = parser.parse_args()
    try:
        entrada = Entrada.model_validate_json(args.entrada.read_text(encoding="utf-8"))
    except ValidationError as exc:
        print(json.dumps({
            "ok": False,
            "error": {"codigo": "entrada_invalida", "campos": campos_invalidos(exc)},
            "llamadas_api": 0,
        }, ensure_ascii=False, indent=2))
        return 2
    except (OSError, UnicodeError):
        print(json.dumps({"ok": False, "error": {"codigo": "archivo_inaccesible"}}))
        return 2

    resultado = motor(entrada)
    print(json.dumps(resultado, ensure_ascii=False, indent=2))
    return 0 if resultado["ok"] else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    sys.exit(main())
