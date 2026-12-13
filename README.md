# Motor de cobros de fachu.dev

Preentrega 2 de Forward Deployed Engineer. El motor interpreta consultas sobre cargos de mantenimiento y hosting y devuelve una recomendación estructurada. El cálculo del vencimiento respecto al mes elegido y las restricciones sobre la propuesta siguen reglas fijas. Los importes, el IPC, el registro de cargos y la cuenta corriente pertenecen al flujo completo diseñado en la PE1.

## Ejecutar desde un clon limpio

Requisitos: Python 3.11 o posterior y acceso a la API de OpenAI.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Completá `OPENAI_API_KEY` en `.env`, que está excluido de Git, y cargá el archivo en tu terminal:

```sh
set -a
source .env
set +a
python src/motor.py ejemplos/entrada.json
python src/motor.py ejemplos/entrada_invalida.json
```

El segundo comando imprime un error estructurado de entrada y termina con código 2 sin llamar a la API. Si un proveedor falla o se agotan los reintentos de salida, el motor termina con código 1.

## Contrato y validación

| Modelo | Campos y reglas |
| --- | --- |
| `Entrada` | `periodo` exige año y mes válidos en `AAAA-MM`, `modalidad_cobro` es un enum, `consulta` tiene de 10 a 1500 caracteres. `nota` y `fecha_renovacion` son opcionales. |
| `Salida` | `decision` es un enum, `motivo` tiene de 12 a 350 caracteres y `requiere_humano` es un booleano estricto que coincide con la decisión de revisión. |

Los dos modelos rechazan campos adicionales. El motor calcula si la renovación anual pertenece al período y rechaza una propuesta de cargo independiente para un hosting incluido o para una renovación anual sin fecha válida en el período. La marca de revisión solicita resolver una excepción. La aprobación de cualquier cargo es una operación aparte.

## Cinco consultas y métricas

```sh
python -m src.evaluar ejemplos/casos_pe2.json --salida evidencias/mediciones.json
```

El lote trae cinco ejemplos anonimizados construidos a partir de los escenarios de la PE1. Incluye mantenimiento mensual, renovación anual, hosting incluido, una nota contradictoria y una consulta fuera de tema. El resultado conserva las decisiones esperadas, las decisiones obtenidas y los promedios de las ejecuciones con `usage` disponible. Un error de clave, saldo o límite de gasto detiene el lote. Los resultados de ensayo quedan en `evidencias/`, fuera de Git.

- **Validación:** comprueba si la respuesta satisface el contrato.
- **Acierto de la decisión:** compara la clase sugerida con el resultado esperado de cada caso evaluable. Un error de API sin respuesta del modelo no mide acierto. Este indicador aproxima una parte del KPI técnico de la PE1. La meta de 95 % de cargos correctos requiere evaluar además cliente, servicio, período, importe y factura, con una muestra más amplia.
- **Tokens y costo:** suma el uso informado por la API de todos los intentos del caso. Si falta el uso en alguno, los totales quedan en `null`. Los precios estándar por millón de tokens son USD 0,75 de entrada, USD 0,075 de entrada cacheada y USD 4,50 de salida. [Ficha del modelo](https://developers.openai.com/api/docs/models/gpt-5.4-mini).
- **Latencia:** tiempo de pared desde que empieza el motor hasta que devuelve el resultado, incluidos los intentos de corrección.

## Decisiones de diseño

El modelo fijado es `gpt-5.4-mini-2026-03-17` con esfuerzo de razonamiento `none`. El caso requiere clasificar notas cortas con esquema estricto y favorece un modelo rápido con una tarifa publicada. La precisión en fachu.dev se verifica con el lote.

`src/prompt.txt` define el significado de las decisiones y cómo responder a notas contradictorias. Se manda el esquema de Pydantic como Structured Outputs y se valida también en el motor para aplicar las reglas de coherencia. Si la primera respuesta es inválida, se registra la ruta y el tipo de error, y se solicita una corrección en un segundo intento. Si este falla, se devuelve un error estructurado. La API también puede devolver un rechazo o un error HTTP, de conexión o de cuota. Esos eventos se conservan como errores diferenciados.

## Pruebas locales

```sh
python -m unittest discover -s tests -v
```

Las pruebas locales controlan el contrato y los intentos mediante respuestas programadas. La ejecución del lote con credenciales es la que produce evidencia de uso real para la entrega.
