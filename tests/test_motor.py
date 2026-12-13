import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from pydantic import ValidationError

from src.evaluar import Lote, evaluar
from src.motor import Entrada, Salida, motor
from src.proveedor import ErrorProveedor, RespuestaModelo, Uso, llamar_openai


def respuesta(decision, *, revision=False, uso=Uso(120, 40)):
    texto = json.dumps({
        "decision": decision,
        "motivo": "La nota refleja las condiciones de cobro del servicio.",
        "requiere_humano": revision,
    })
    return RespuestaModelo(texto=texto, uso=uso)


class MotorTest(unittest.TestCase):
    def setUp(self):
        self.entrada = Entrada(
            periodo="2026-12",
            modalidad_cobro="incluido_en_mensual",
            consulta="¿Hay que cobrar el hosting por separado?",
            nota="El hosting forma parte del abono.",
        )

    def test_entrada_invalida_identifica_tres_campos(self):
        with self.assertRaises(ValidationError) as detalle:
            Entrada(periodo="2026-13", modalidad_cobro="eventual", consulta="abc")
        self.assertEqual(
            {error["loc"][0] for error in detalle.exception.errors()},
            {"periodo", "modalidad_cobro", "consulta"},
        )

    def test_propuesta_para_hosting_incluido_reintenta_y_suma_uso(self):
        llamar = Mock(side_effect=[
            respuesta("proponer_cargo"),
            respuesta("incluido_en_abono", uso=Uso(200, 40, 20)),
        ])
        with self.assertLogs("src.motor", level="WARNING"):
            salida = motor(self.entrada, llamar=llamar)
        self.assertTrue(salida["ok"])
        self.assertEqual(salida["salida"]["decision"], "incluido_en_abono")
        self.assertEqual(salida["tokens"], {"entrada": 320, "salida": 80, "entrada_cacheada": 20})
        self.assertAlmostEqual(salida["costo_usd"], 0.0005865)
        self.assertEqual(llamar.call_count, 2)
        self.assertIn('"campo": "decision"', llamar.call_args.args[0])

    def test_devuelve_error_si_persisten_los_datos_invalidos(self):
        llamar = Mock(return_value=respuesta("requiere_revision"))
        with self.assertLogs("src.motor", level="WARNING"):
            salida = motor(self.entrada, llamar=llamar)
        self.assertFalse(salida["ok"])
        self.assertEqual(salida["error"]["codigo"], "salida_invalida")
        self.assertEqual(salida["error"]["campos"][0]["campo"], "requiere_humano")
        self.assertEqual(len(salida["validaciones_fallidas"]), 2)

    def test_cuota_despues_de_reintento_no_inventa_costo_total(self):
        llamar = Mock(side_effect=[
            respuesta("proponer_cargo"),
            ErrorProveedor("limite_o_cuota_api", "Cuota insuficiente."),
        ])
        with self.assertLogs("src.motor", level="WARNING"):
            salida = motor(self.entrada, llamar=llamar)
        self.assertEqual(salida["error"]["codigo"], "limite_o_cuota_api")
        self.assertEqual(salida["llamadas_api"], 2)
        self.assertIsNone(salida["tokens"])
        self.assertIsNone(salida["costo_usd"])

    def test_renovacion_fuera_del_periodo_no_admite_cargo(self):
        entrada = Entrada(
            periodo="2026-12", modalidad_cobro="anual", fecha_renovacion="2027-01-06",
            consulta="¿Corresponde renovar el abono en este cierre?",
        )
        datos = entrada.datos_para_el_modelo()
        self.assertFalse(datos["renovacion_en_periodo"])
        with self.assertRaises(ValidationError):
            Salida.model_validate_json(respuesta("proponer_cargo").texto, context=datos)

    def test_rechazo_explicito_se_notifica_sin_reintento(self):
        llamar = Mock(return_value=RespuestaModelo(texto="", uso=Uso(20, 10), rechazo=True))
        salida = motor(self.entrada, llamar=llamar)
        self.assertEqual(llamar.call_count, 1)
        self.assertEqual(salida["error"]["codigo"], "rechazo_modelo")
        self.assertEqual(salida["tokens"]["salida"], 10)

    def test_lote_de_pe2_respeta_el_contrato(self):
        ruta = Path(__file__).resolve().parents[1] / "ejemplos" / "casos_pe2.json"
        lote = Lote.model_validate_json(ruta.read_text(encoding="utf-8"))
        self.assertEqual(len(lote.casos), 5)
        self.assertIn("fuera_de_tema", {caso.decision_esperada for caso in lote.casos})
        self.assertIn("requiere_revision", {caso.decision_esperada for caso in lote.casos})

    @patch.dict(os.environ, {"OPENAI_API_KEY": "clave-ficticia-para-pruebas"})
    @patch("src.proveedor.urlopen")
    def test_proveedor_lee_usage_y_envia_el_esquema(self, abrir):
        cuerpo = {
            "status": "completed",
            "usage": {"input_tokens": 80, "output_tokens": 24, "input_tokens_details": {"cached_tokens": 12}},
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "{}"}]}],
        }
        abrir.return_value = io.BytesIO(json.dumps(cuerpo).encode("utf-8"))
        resultado = llamar_openai("Prompt de prueba", {"periodo": "2026-12"}, Salida.model_json_schema())
        self.assertEqual(resultado.uso, Uso(80, 24, 12))
        payload = json.loads(abrir.call_args.args[0].data)
        self.assertTrue(payload["text"]["format"]["strict"])
        self.assertFalse(payload["store"])

    @patch.dict(os.environ, {"OPENAI_API_KEY": "clave-ficticia-para-pruebas"})
    @patch("src.proveedor.urlopen")
    def test_proveedor_distingue_el_error_429(self, abrir):
        abrir.side_effect = HTTPError("https://api.openai.com/", 429, "Rate limit", None, None)
        with self.assertRaises(ErrorProveedor) as detalle:
            llamar_openai("Prompt de prueba", {}, {})
        self.assertEqual(detalle.exception.codigo, "limite_o_cuota_api")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "clave-ficticia-para-pruebas"})
    @patch("src.proveedor.urlopen")
    def test_proveedor_identifica_cuota_insuficiente_sin_exponer_el_cuerpo(self, abrir):
        for codigo in ("insufficient_quota", "credit_balance_exhausted"):
            with self.subTest(codigo=codigo):
                error = {"code": codigo, "type": "insufficient_quota", "message": "detalle de la cuenta"}
                cuerpo = io.BytesIO(json.dumps({"error": error}).encode("utf-8"))
                abrir.side_effect = HTTPError("https://api.openai.com/", 429, "Rate limit", None, cuerpo)
                with self.assertRaises(ErrorProveedor) as detalle:
                    llamar_openai("Prompt de prueba", {}, {})
                self.assertEqual(detalle.exception.codigo, "cuota_api_insuficiente")
                self.assertNotIn("detalle de la cuenta", str(detalle.exception))

    @patch("src.evaluar.motor")
    def test_lote_se_detiene_sin_asignar_precision_si_falta_cuota(self, ejecutar):
        ruta = Path(__file__).resolve().parents[1] / "ejemplos" / "casos_pe2.json"
        lote = Lote.model_validate_json(ruta.read_text(encoding="utf-8"))
        ejecutar.return_value = {
            "ok": False, "salida": None, "tokens": None, "validaciones_fallidas": [],
            "error": {"codigo": "cuota_api_insuficiente"},
        }
        informe = evaluar(lote)
        self.assertEqual(ejecutar.call_count, 1)
        self.assertEqual(informe["casos_evaluables"], 0)
        self.assertIsNone(informe["decisiones_correctas_pct"])
