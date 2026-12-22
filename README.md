# Banco de sangre: que no se venza ni falte

Solución al **Problema 2 · Back-end e integraciones** del Desafío Técnico UC CHRISTUS.

Servicio que lleva el inventario de un banco de sangre: registra donaciones y calcula su vencimiento, reserva la unidad adecuada para cada solicitud (compatibilidad ABO/Rh + priorización + FEFO), descarta lo vencido, alerta antes de que un grupo se acabe y lista a los donantes convocables.

- **Núcleo**: librería Python (solo stdlib) en `banco_sangre/`.
- **API REST**: FastAPI (`banco_sangre/api.py`).
- **CLI/demo**: procesa el paquete de datos completo y genera informe (`python -m banco_sangre`).
- **Pruebas**: pytest, 31 tests, incluidos los 7 criterios de aceptación cargados desde `datos/ejemplos_aceptacion.json`.

---

## 1. Arquitectura elegida y modelo de priorización

### Arquitectura

Una sola librería de dominio (`BancoDeSangre`) con toda la lógica de negocio, y dos fachadas delgadas encima: la API REST y el CLI. Sin base de datos: el estado vive en memoria, protegido por un lock. Para el alcance del desafío (un banco, 200 unidades, lote de solicitudes) es suficiente y mantiene el dominio puro y testeable; el reemplazo natural en producción es una base de datos transaccional con row locking, sin tocar las reglas.

```
banco_sangre/__init__.py   ← dominio: estados, vencimientos, compatibilidad,
                             reserva idempotente, alertas, donantes, recomendación
banco_sangre/api.py        ← FastAPI sobre el dominio (valida con pydantic)
banco_sangre/__main__.py   ← CLI: procesa el paquete y escribe informe.json + bitacora.csv
tests/                     ← CA1–CA7, máquina de estados, concurrencia, API, lote real
datos/                     ← paquete original del desafío (sin cambios)
```

### Modelo de estados de una unidad

```
                    ┌──────────────┐
   donación         │  disponible  │◄──────── expira reserva (24 h) ──┐
   ───────────────► │              │                                    │
                    └──┬───────┬───┘                                    │
        reserva        │       │  transfusión directa                  │
        (idempotente)  ▼       │  (unidades ya asignadas)              │
                    ┌──────────┴───┐                                   │
                    │   reservada  │───────────────────────────────────┘
                    └──┬───────┬───┘
           transfusión  │       │  expira reserva (24 h sin uso)
                       ▼       ▼
              ┌────────────┐  (vuelve a disponible)
              │transfundida│  (estado final)
              └────────────┘

  disponible ──┐
  reservada ───┴──► descartada (vencida al evaluarse, o baja)  (estado final)
```

Reglas de transición (`TRANSICIONES` en el código): cualquier cambio fuera de la tabla se rechaza con `TransicionInvalida`. `transfundida` y `descartada` son finales. Una unidad vencida jamás se reserva ni se transfunde: al evaluarse (reserva o transfusión) se descarta en el acto y la operación sobre ella se rechaza (CA6).

### Modelo de priorización al reservar

Dado un receptor de glóbulos rojos, las unidades candidatas se ordenan por:

1. **Grupo idéntico** al del receptor.
2. **Compatibles que no sean O negativo** (A- para un A+ entra aquí, antes que O-).
3. **O negativo al final** (se preserva para receptores O-).

A igual criterio, **gana la que vence antes** (FEFO, first-expire-first-out). La compatibilidad implementada: O recibe O; A recibe A u O; B recibe B u O; AB recibe cualquiera; Rh negativo solo recibe Rh negativo, Rh positivo recibe ambos (tabla completa verificada por test paramétrico).

La reserva es **atómica**: si se piden 3 y hay 2 compatibles, se rechaza toda la solicitud y no queda ninguna unidad tomada a medias.

### Idempotencia y concurrencia

- Una misma `request_id` repetida no reserva dos veces: la segunda llamada devuelve la reserva original marcada `idempotente: true` (CA5). Las 5 solicitudes duplicadas del paquete se procesan sin duplicar reservas.
- Dos solicitudes simultáneas no pueden llevarse la misma unidad: toda reserva pasa por un lock y re-verifica disponibilidad al elegir. Probado con dos hilos que compiten por la única unidad compatible: exactamente uno la obtiene y el otro recibe `ReservaRechazada`.

---

## 2. Cómo validé los casos límite

Con pytest (32 tests, todos en verde):

| Validación | Test |
|---|---|
| CA1: FEFO entre dos O+ | `test_ca1_fifo_por_vencimiento` |
| CA2: O- queda para el final | `test_ca2_o_negativo_al_final` |
| CA3: rechazo por incompatibilidad | `test_ca3_rechaza_sin_compatibles` |
| CA4: vencimientos y alerta de plaquetas | `test_ca4_vencimientos_y_alerta_plaquetas` |
| CA4b: plaqueta que vence en 2 días NO alerta | `test_ca4_plaquetas_no_alertan_a_2_dias` |
| CA5: idempotencia por request_id | `test_ca5_solicitud_repetida_una_sola_reserva` |
| CA6: vencida se descarta al reservarla | `test_ca6_reservar_vencida_la_descarta` |
| CA6b: vencida no se transfunde | `test_transfundir_vencida_rechaza` |
| CA7: elegibilidad de donantes (90 días, orden) | `test_ca7_donantes_elegibles` |
| Donante diferido no elegible | `test_donante_diferido_no_elegible` |
| Transiciones inválidas se rechazan | `test_transiciones_validas_y_rechazadas` |
| Reserva expira a las 24 h | `test_reserva_expira_a_24h` |
| Dos solicitudes simultáneas por la misma unidad | `test_dos_solicitudes_simultaneas_misma_unidad` |
| Reserva atómica (no parcial) | `test_reserva_atomica_cantidad_parcial` |
| Tabla de compatibilidad completa (8 receptores) | `test_tabla_compatibilidad` |
| Lote real: 200 unidades, 40 solicitudes, 5 duplicadas | `test_lote_completo_paquete` |
| API REST: donación, reserva, transfusión, bitácora, errores | `tests/test_api.py` (9 tests) |

Los casos CA1–CA7 **no están hardcodeados**: los tests los construyen desde `datos/ejemplos_aceptacion.json`, el archivo de resultados esperados que venía con el paquete.

### Corrida del lote real (fecha de referencia 16-12-2026)

```
solicitudes: 40 · únicas: 35 · procesadas ok: 34 · duplicadas ignoradas: 5 · rechazadas: 1
```

- La única rechazada es REQ-0031 (O-, no queda ninguna unidad O- compatible: stock real 0).
- Tras el lote, **los 8 grupos quedan bajo umbral** (O-, B-, AB+ y AB- en cero) y el informe genera la convocatoria de donantes elegibles por grupo en alerta, ordenada por más tiempo sin donar.
- Bitácora: cada cambio de estado queda registrado con marca de tiempo, estado anterior, nuevo y motivo (`salida/bitacora.csv`).

---

## 3. Qué herramientas de IA usé y qué corregí manualmente

Usé un agente de código (Hermes Agent con modelo GLM) para: la primera versión de la librería, los tests y este README. Mi trabajo fue de arquitecto/revisor: definí el diseño (máquina de estados explícita, reserva atómica, priorización en tres niveles), revisé cada regla contra el enunciado y corregí a mano:

1. **Un test que codificaba mal la regla de O-**: el test esperaba que la segunda reserva de un A+ tomara O- directamente; lo correcto según el enunciado es agotar los compatibles no-O- (A-) antes de tocar O-. El código estaba bien, el test no.
2. **El test del lote contaba doble**: sumaba las reservas de las solicitudes duplicadas (idempotentes) al verificar unicidad de unidades.
3. **La proyección de demanda duplicaba réplicas**: `registrar_demanda` contaba las solicitudes repetidas como demanda nueva; lo deduplico por `request_id`.

Las reglas de negocio, los criterios de aceptación y la interpretación del enunciado los validé yo, línea por línea, contra `ejemplos_aceptacion.json`.

Horas aproximadas: 5.

---

## Uso

```bash
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

# pruebas (32)
pytest

# demo: procesa el paquete completo y escribe salida/informe.json + bitacora.csv
python -m banco_sangre datos -o salida

# API REST
uvicorn banco_sangre.api:app --reload
# docs interactivas: http://127.0.0.1:8000/docs
```

### API (resumen)

| Método y ruta | Qué hace |
|---|---|
| `POST /donaciones` | registra donación (grupo, componente, fecha extracción) y devuelve vencimiento |
| `POST /solicitudes` | reserva unidades para un receptor (idempotente por `request_id`) |
| `POST /transfusiones` | marca unidad transfundida (rechaza vencidas) |
| `POST /expirar-reservas` | libera reservas con más de 24 h |
| `GET /unidades` | inventario (filtros por estado/grupo) |
| `GET /alertas` | vencimiento próximo + stock bajo umbral |
| `GET /donantes/convocables/{grupo}` | elegibles del grupo, más tiempo sin donar primero |
| `GET /recomendacion-semanal` | cuántas unidades pedir por grupo esta semana |
| `GET /bitacora` | registro de cada cambio de estado |

Errores de negocio con HTTP 422 (rechazos) y 404 (inexistente); validación de entrada con pydantic (grupo `^(O|A|B|AB)[+-]$`, etc.).

---

## Recomendación semanal ("suma si…")

`GET /recomendacion-semanal` sugiere cuántas unidades de glóbulos rojos pedir por grupo:

```
sugerido = déficit respecto al umbral
         + unidades disponibles que vencen dentro del horizonte (7 días)
         + demanda esperada de la semana
```

La demanda esperada usa el mix histórico por grupo del paquete de solicitudes, proyectado linealmente al horizonte. **Supuesto explícito**: el paquete trae un solo día de solicitudes (16-12), así que la proyección lineal es la heurística más simple defendible; con historia real se reemplaza por promedio móvil o estacionalidad. Los tres componentes se devuelven por separado para que quien decide pueda auditar el número final.

## Pregunta para la defensa: piden 30 O- y solo hay 12

El sistema **rechaza atómicamente** la solicitud completa (no reserva las 12 a medias: o se cumplen las 30 o ninguna, para no dejar al hospital creyendo que tiene sangre que no tiene) y el rechazo explícito dispara el flujo de reposición: alerta de stock O- (umbral 10, quedó en 0), convocatoria de donantes O- elegibles ordenada por más tiempo sin donar, y la recomendación semanal refleja el déficit. En la práctica clínica, además, un faltante de esa magnitud escalaría al coordinador regional (fuera del alcance del desafío, pero es el siguiente paso natural del diseño).

## Supuestos

- Fecha de referencia 16-12-2026 (la del paquete) para vencimientos, alertas y elegibilidad.
- Vida útil: glóbulos rojos 42 días, plaquetas 5, plasma 365 (valores del enunciado, no norma técnica).
- Compatibilidad solo para glóbulos rojos (el enunciado deja plaquetas y plasma fuera de alcance); plaquetas y plasma igualmente se inventarían, vencerían, alertarían y reservarían por grupo idéntico.
- Reserva de cantidad >1: se satisfacen todas con unidades compatibles según el orden de priorización (el enunciado no fija si se puede cumplir parcial; elegimos todo-o-nada por seguridad).
- Autenticación y persistencia fuera de alcance, según el enunciado.

## Datos

El paquete original del desafío está en `datos/` sin modificaciones, incluidos los códigos de la Norma Técnica N°231 (`codigos_n231/`). El campo `establecimiento_deis` de las solicitudes se valida contra `establecimientos.csv` en la API (hospital ficticio 999003) y los identificadores de paciente usan tipo 7 (número de historia clínica) según esa norma.
