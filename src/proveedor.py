"""Cliente HTTP de la API Responses de OpenAI."""

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MODELO = "gpt-5.4-mini-2026-03-17"
URL_RESPONSES = "https://api.openai.com/v1/responses"


@dataclass(frozen=True)
class Uso:
    entrada: int
    salida: int
    entrada_cacheada: int = 0

    def costo(self) -> Decimal:
        # USD por millón de tokens para el modelo fijado arriba.
        entrada = (self.entrada - self.entrada_cacheada) * Decimal("0.75")
        cache = self.entrada_cacheada * Decimal("0.075")
        salida = self.salida * Decimal("4.50")
        return (entrada + cache + salida) / 1_000_000


@dataclass(frozen=True)
class RespuestaModelo:
    texto: str
    uso: Uso | None
    estado: str = "completed"
    rechazo: bool = False


class ErrorProveedor(RuntimeError):
    def __init__(self, codigo: str, mensaje: str, *, hubo_llamada: bool = True):
        super().__init__(mensaje)
        self.codigo = codigo
        self.hubo_llamada = hubo_llamada


def llamar_openai(instrucciones: str, datos: dict, esquema: dict) -> RespuestaModelo:
    clave = os.getenv("OPENAI_API_KEY", "").strip()
    if not clave:
        raise ErrorProveedor(
            "clave_ausente", "Falta configurar OPENAI_API_KEY.", hubo_llamada=False
        )

    payload = {
        "model": MODELO,
        "instructions": instrucciones,
        "input": json.dumps(datos, ensure_ascii=False),
        "text": {"format": {
            "type": "json_schema", "name": "clasificacion_cobro",
            "strict": True, "schema": esquema,
        }},
        "reasoning": {"effort": "none"},
        "max_output_tokens": 400,
        "store": False,
    }
    peticion = Request(
        URL_RESPONSES,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {clave}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(peticion, timeout=20) as respuesta:
            cuerpo = json.load(respuesta)
    except HTTPError as exc:
        errores = {
            401: ("autenticacion_api", "OpenAI rechazó la credencial."),
            403: ("permiso_api", "La clave no tiene acceso al recurso solicitado."),
        }
        if exc.code == 429:
            codigo, mensaje = clasificar_limite(exc)
        else:
            codigo, mensaje = errores.get(exc.code, ("error_api", f"OpenAI respondió HTTP {exc.code}."))
        raise ErrorProveedor(codigo, mensaje) from None
    except (URLError, TimeoutError, HTTPException):
        raise ErrorProveedor("conexion_api", "No se completó la conexión con OpenAI.") from None
    except ValueError:
        raise ErrorProveedor("respuesta_api_ilegible", "OpenAI devolvió un cuerpo ilegible.") from None

    try:
        fragmentos = [
            item
            for salida in cuerpo.get("output", [])
            if salida.get("type") == "message"
            for item in salida.get("content", [])
        ]
        texto = "".join(item["text"] for item in fragmentos if item.get("type") == "output_text")
        rechazo = any(item.get("type") == "refusal" for item in fragmentos)
    except (AttributeError, KeyError, TypeError):
        raise ErrorProveedor("respuesta_api_ilegible", "La API devolvió un cuerpo inesperado.") from None
    return RespuestaModelo(
        texto=texto,
        uso=extraer_uso(cuerpo.get("usage")),
        estado=cuerpo.get("status", "desconocido"),
        rechazo=rechazo,
    )


def clasificar_limite(error: HTTPError) -> tuple[str, str]:
    try:
        datos = json.loads(error.read(8192))
        detalle = datos.get("error", {})
        codigo = detalle.get("code")
        tipo = detalle.get("type")
    except (AttributeError, OSError, TypeError, ValueError):
        codigo = tipo = None
    if codigo == "credit_balance_exhausted":
        return "cuota_api_insuficiente", "OpenAI indicó que el saldo de API está agotado."
    if codigo in ("api_key_spend_limit_exceeded", "billing_hard_limit_reached"):
        return "limite_gasto_api", "OpenAI indicó que se alcanzó un límite de gasto."
    if codigo == "rate_limit_exceeded":
        return "limite_temporal_api", "OpenAI indicó un límite temporal de solicitudes."
    if codigo == "insufficient_quota" or tipo == "insufficient_quota":
        return "cuota_api_insuficiente", "OpenAI indicó que el proyecto no tiene cuota disponible."
    return "limite_o_cuota_api", "OpenAI informó un límite de uso o cuota insuficiente."


def extraer_uso(uso: dict | None) -> Uso | None:
    if not isinstance(uso, dict):
        return None
    detalles = uso.get("input_tokens_details") or {}
    if not isinstance(detalles, dict):
        return None
    entrada = uso.get("input_tokens")
    salida = uso.get("output_tokens")
    cacheada = detalles.get("cached_tokens", 0)
    if any(type(valor) is not int or valor < 0 for valor in (entrada, salida, cacheada)):
        return None
    return Uso(entrada, salida, cacheada) if cacheada <= entrada else None
