"""Ejecuta los casos contra la API y guarda las mediciones de cada consulta."""

import argparse
import json
import logging
from pathlib import Path
from statistics import mean

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .motor import Decision, Entrada, motor


class Caso(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    caso: str = Field(min_length=1)
    entrada: Entrada
    decision_esperada: Decision

class Lote(BaseModel):
    casos: list[Caso] = Field(min_length=1)


def evaluar(lote: Lote) -> dict:
    filas = []
    for caso in lote.casos:
        resultado = motor(caso.entrada)
        salida = resultado["salida"]
        filas.append({
            "caso": caso.caso,
            "consulta": caso.entrada.consulta,
            "decision_esperada": caso.decision_esperada.value,
            "valido": resultado["ok"],
            "decision_correcta": bool(salida and salida["decision"] == caso.decision_esperada),
            **resultado,
        })
        if (resultado["error"] or {}).get("codigo") in {
            "clave_ausente", "autenticacion_api", "permiso_api",
            "cuota_api_insuficiente", "limite_gasto_api",
        }:
            break

    medidas = [fila for fila in filas if fila["tokens"] is not None]
    evaluables = [
        fila for fila in filas if fila["valido"] or fila["validaciones_fallidas"]
        or (fila["error"] or {}).get("codigo") == "rechazo_modelo"
    ]
    return {
        "casos_previstos": len(lote.casos),
        "casos_ejecutados": len(filas),
        "casos_con_usage": len(medidas),
        "casos_evaluables": len(evaluables),
        "resultados": filas,
        "promedios": {
            "tokens_entrada": round(mean(fila["tokens"]["entrada"] for fila in medidas), 2) if medidas else None,
            "tokens_salida": round(mean(fila["tokens"]["salida"] for fila in medidas), 2) if medidas else None,
            "costo_usd": round(mean(fila["costo_usd"] for fila in medidas), 9) if medidas else None,
            "latencia_ms": round(mean(fila["latencia_ms"] for fila in medidas), 1) if medidas else None,
        },
        "validacion_pct": round(100 * sum(fila["valido"] for fila in evaluables) / len(evaluables), 2)
        if evaluables else None,
        "decisiones_correctas_pct": round(
            100 * sum(fila["decision_correcta"] for fila in evaluables) / len(evaluables), 2
        ) if evaluables else None,
        "meta_tecnica_pe1_pct": 95,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("casos", type=Path)
    parser.add_argument("--salida", type=Path, default=Path("evidencias/mediciones.json"))
    args = parser.parse_args()
    try:
        lote = Lote.model_validate_json(args.casos.read_text(encoding="utf-8"))
    except (OSError, ValidationError, UnicodeError):
        parser.error("No se pudo cargar un lote válido.")
    try:
        resultado = evaluar(lote)
        args.salida.parent.mkdir(parents=True, exist_ok=True)
        texto = json.dumps(resultado, ensure_ascii=False, indent=2) + "\n"
        args.salida.write_text(texto, encoding="utf-8")
    except OSError:
        parser.error("No se pudo leer el prompt o guardar las mediciones.")
    print(texto, end="")
    return 0 if all(fila["ok"] for fila in resultado["resultados"]) else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    raise SystemExit(main())
