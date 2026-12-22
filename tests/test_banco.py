"""Pruebas de los criterios de aceptación CA1–CA7 (desde ejemplos_aceptacion.json),
máquina de estados, idempotencia, concurrencia y corrida del lote real."""
from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from banco_sangre import (
    BancoDeSangre, BancoError, Donante, ReservaRechazada, TransicionInvalida,
    Unidad, compatibles, vencimiento,
)

DIR_DATOS = Path(__file__).resolve().parent.parent / "datos"
CA = json.loads((DIR_DATOS / "ejemplos_aceptacion.json").read_text())
HOY = date.fromisoformat(CA["fecha_referencia"])  # 2026-12-16
AHORA = datetime(2026, 12, 16, 8, 0)


def banco_min(unidades: list[Unidad], hoy: date = HOY) -> BancoDeSangre:
    b = BancoDeSangre(hoy)
    for u in unidades:
        b.agregar_unidad(u)
    return b


def unidad_de_caso(caso: dict, i: int = 0) -> Unidad:
    """Construye una Unidad desde una entrada de ejemplos_aceptacion.json.

    Los casos dan `vence` (no fecha_extraccion); se calcula la extracción
    que produce ese vencimiento según la vida útil del componente.
    """
    from banco_sangre import VIDA_UTIL

    comp = caso.get("componente", "globulos_rojos")
    vence = date.fromisoformat(caso["vence"])
    extraccion = vence - timedelta(days=VIDA_UTIL[comp])
    return Unidad(caso["unidad_id"], caso["grupo"], comp, extraccion, caso.get("estado", "disponible"))


# ---------------------------------------------------------------- CA1–CA3: reserva


def test_ca1_fifo_por_vencimiento():
    """CA1: entre U-101 (vence 20-12) y U-102 (vence 18-12), receptor O+ -> U-102."""
    c = CA["CA1"]
    b = banco_min([unidad_de_caso(u) for u in c["unidades"]])
    r = b.reservar("REQ-CA1", c["receptor"], "globulos_rojos", 1, AHORA)
    assert r["reservadas"] == [c["esperado_reserva"]]
    assert b.unidades["U-101"].estado == "disponible"


def test_ca2_o_negativo_al_final():
    """CA2: receptor A+ con A-, O+ y O- disponibles -> reserva O+ (U-302); O- queda al final."""
    c = CA["CA2"]
    b = banco_min([unidad_de_caso(u) for u in c["unidades"]])
    r = b.reservar("REQ-CA2", c["receptor"], "globulos_rojos", 1, AHORA)
    assert r["reservadas"] == [c["esperado_reserva"]]
    assert b.unidades[c["queda_para_el_final"]].estado == "disponible"
    # segunda reserva: A- (compatible no O-) tiene prioridad sobre O-
    r2 = b.reservar("REQ-CA2b", c["receptor"], "globulos_rojos", 1, AHORA)
    assert r2["reservadas"] == ["U-301"]
    # recién cuando agota compatibles no-O- usa O- (queda para el final)
    r3 = b.reservar("REQ-CA2c", c["receptor"], "globulos_rojos", 1, AHORA)
    assert r3["reservadas"] == [c["queda_para_el_final"]]


def test_ca3_rechaza_sin_compatibles():
    """CA3: receptor A- con solo O+ y A+ -> rechazada."""
    c = CA["CA3"]
    b = banco_min([unidad_de_caso(u) for u in c["unidades"]])
    with pytest.raises(ReservaRechazada, match="sin unidades compatibles"):
        b.reservar("REQ-CA3", c["receptor"], "globulos_rojos", 1, AHORA)


# ---------------------------------------------------------------- CA4: vencimiento y alertas


def test_ca4_vencimientos_y_alerta_plaquetas():
    """CA4: GR del 05-11 vencen 17-12; plaquetas del 12-12 vencen 17-12 y alertan 'vence en 1 día'."""
    c = CA["CA4"]
    gr = vencimiento("globulos_rojos", date.fromisoformat(c["glóbulos_rojos_extraidos"]))
    assert gr == date.fromisoformat(c["esperado_vence"])
    pl = vencimiento("plaquetas", date.fromisoformat(c["plaquetas_extraidas"]))
    assert pl == date.fromisoformat(c["plaquetas_esperado_vence"])

    b = banco_min([
        Unidad("U-CA4a", "O+", "globulos_rojos", c["glóbulos_rojos_extraidos"], "disponible"),
        Unidad("U-CA4b", "O+", "plaquetas", c["plaquetas_extraidas"], "disponible"),
    ])
    alertas = {a["unidad_id"]: a for a in b.alertas_vencimiento({"globulos_rojos": 3, "plaquetas": 1})}
    # GR vence en 1 día (<= 3): alerta; plaquetas vence en 1 día (<= 1): alerta
    assert alertas["U-CA4b"]["dias_restantes"] == 1
    assert alertas["U-CA4a"]["dias_restantes"] == 1
    assert "U-CA4b" in alertas  # plaquetas: vence en 1 día


def test_ca4_plaquetas_no_alertan_a_2_dias():
    """Una placa que vence en 2 días NO alerta (umbral plaquetas = 1)."""
    b = banco_min([Unidad("U-P2", "O+", "plaquetas", HOY - timedelta(days=3), "disponible")])
    assert b.alertas_vencimiento({"plaquetas": 1}) == []


# ---------------------------------------------------------------- CA5: idempotencia


def test_ca5_solicitud_repetida_una_sola_reserva():
    """CA5: misma request_id dos veces -> una sola reserva."""
    c = CA["CA5"]
    b = banco_min([Unidad("U-901", "O+", "globulos_rojos", HOY - timedelta(days=5), "disponible"),
                   Unidad("U-902", "O+", "globulos_rojos", HOY - timedelta(days=6), "disponible")])
    r1 = b.reservar(c["request_id"], "O+", "globulos_rojos", 1, AHORA)
    r2 = b.reservar(c["request_id"], "O+", "globulos_rojos", 1, AHORA)
    assert r2["idempotente"] is True
    assert r1["reservadas"] == r2["reservadas"]
    reservadas = [u for u in b.unidades.values() if u.estado == "reservada"]
    assert len(reservadas) == c["esperado_reservas"]


# ---------------------------------------------------------------- CA6: vencida se descarta


def test_ca6_reservar_vencida_la_descarta():
    """CA6: unidad vencida al intentar reservarla -> rechaza y queda descartada."""
    c = CA["CA6"]["unidad"]
    b = banco_min([Unidad(c["unidad_id"], c["grupo"], c["componente"], c["fecha_extraccion"], "disponible")])
    with pytest.raises(ReservaRechazada):
        b.reservar("REQ-CA6", "O+", "globulos_rojos", 1, AHORA)
    assert b.unidades[c["unidad_id"]].estado == "descartada"
    # y quedó registrada en la bitácora
    assert any(e.unidad_id == c["unidad_id"] and e.estado_nuevo == "descartada" for e in b.bitacora)


def test_transfundir_vencida_rechaza():
    b = banco_min([Unidad("U-V", "O+", "globulos_rojos", HOY - timedelta(days=43), "disponible")])
    with pytest.raises(BancoError):
        b.transfundir("U-V", AHORA)
    assert b.unidades["U-V"].estado == "descartada"


# ---------------------------------------------------------------- CA7: donantes elegibles


def test_ca7_donantes_elegibles():
    """CA7: D-10 (últ. 10-09) elegible, D-11 (últ. 01-10) no; orden: más tiempo sin donar primero."""
    c = CA["CA7"]
    b = BancoDeSangre(HOY)
    for d in c["donantes"]:
        b.agregar_donante(Donante(d["donante_id"], "O-", d["ultima_donacion"], "no"))
    got = b.donantes_convocables("O-")
    assert [d["donante_id"] for d in got] == c["esperado_elegibles"]


def test_donante_diferido_no_elegible():
    b = BancoDeSangre(HOY)
    b.agregar_donante(Donante("D-X", "O-", "2026-01-01", "si"))
    assert b.donantes_convocables("O-") == []


# ---------------------------------------------------------------- máquina de estados


def test_transiciones_validas_y_rechazadas():
    b = banco_min([Unidad("U-T1", "O+", "globulos_rojos", HOY - timedelta(days=1), "disponible")])
    b.reservar("R1", "O+", "globulos_rojos", 1, AHORA)
    b.transfundir("U-T1", AHORA)
    with pytest.raises(TransicionInvalida):
        b.transfundir("U-T1", AHORA)  # transfundida -> transfundida no existe
    with pytest.raises(TransicionInvalida):
        b._cambiar_estado(b.unidades["U-T1"], "disponible", "x", AHORA)


def test_reserva_expira_a_24h():
    b = banco_min([Unidad("U-E", "O+", "globulos_rojos", HOY - timedelta(days=1), "disponible")])
    b.reservar("R-E", "O+", "globulos_rojos", 1, AHORA)
    n = b.expirar_reservas(AHORA + timedelta(hours=24, seconds=1))
    assert n == 1
    assert b.unidades["U-E"].estado == "disponible"
    assert b.unidades["U-E"].reservada_por is None


# ---------------------------------------------------------------- concurrencia ("suma si…")


def test_dos_solicitudes_simultaneas_misma_unidad():
    """Dos hilos reservan a la vez para receptores distintos; una sola unidad disponible:
    exactamente uno la obtiene, el otro recibe ReservaRechazada. Sin doble reserva."""
    b = banco_min([Unidad("U-C", "O-", "globulos_rojos", HOY - timedelta(days=2), "disponible")])
    resultados = []
    lock = threading.Lock()

    def worker(req: str, receptor: str):
        try:
            r = b.reservar(req, receptor, "globulos_rojos", 1, AHORA)
            with lock:
                resultados.append((req, r["reservadas"]))
        except BancoError as e:
            with lock:
                resultados.append((req, f"rechazada: {e}"))

    t1 = threading.Thread(target=worker, args=("REQ-A", "O-"))
    t2 = threading.Thread(target=worker, args=("REQ-B", "A+"))  # A+ puede recibir O-
    t1.start(); t2.start(); t1.join(); t2.join()

    ok = [r for r in resultados if isinstance(r[1], list)]
    assert len(ok) == 1, resultados  # exactamente una reserva
    assert b.unidades["U-C"].estado == "reservada"
    assert b.unidades["U-C"].reservada_por in ("REQ-A", "REQ-B")


def test_reserva_atomica_cantidad_parcial():
    """Pedir 3 cuando hay 2: rechaza y NO deja ninguna unidad reservada a medias."""
    b = banco_min([Unidad("U-P1", "O+", "globulos_rojos", HOY - timedelta(days=2), "disponible"),
                   Unidad("U-P2", "O+", "globulos_rojos", HOY - timedelta(days=3), "disponible")])
    with pytest.raises(ReservaRechazada):
        b.reservar("REQ-P", "O+", "globulos_rojos", 3, AHORA)
    assert all(u.estado == "disponible" for u in b.unidades.values())


# ---------------------------------------------------------------- compatibilidad (tabla completa)


@pytest.mark.parametrize("receptor,esperado", [
    ("O-", {"O-"}),
    ("O+", {"O-", "O+"}),
    ("A-", {"A-", "O-"}),
    ("A+", {"A-", "A+", "O-", "O+"}),
    ("B-", {"B-", "O-"}),
    ("B+", {"B-", "B+", "O-", "O+"}),
    ("AB-", {"AB-", "A-", "B-", "O-"}),
    ("AB+", {"AB-", "AB+", "A-", "A+", "B-", "B+", "O-", "O+"}),
])
def test_tabla_compatibilidad(receptor, esperado):
    assert compatibles(receptor) == esperado


# ---------------------------------------------------------------- lote real del paquete


def test_lote_completo_paquete():
    """Corrida end-to-end con los 200 unidades y 40 solicitudes reales del paquete."""
    from banco_sangre import procesar_paquete

    informe = procesar_paquete(DIR_DATOS)
    r = informe["resumen"]
    assert r["solicitudes"] == 40
    assert r["unicas"] == 35
    assert r["procesadas_ok"] + r["idempotentes_ignoradas"] + r["rechazadas"] == 40
    # las 5 repetidas del paquete se ignoran, no duplican reserva
    assert r["idempotentes_ignoradas"] == 5
    # cada unidad reservada pertenece a una sola solicitud (excluye réplicas idempotentes)
    reservadas = [u for u in informe["solicitudes"] if u["estado"] == "ok" and not u.get("idempotente")]
    ids = [uid for s in reservadas for uid in s["reservadas"]]
    assert len(ids) == len(set(ids))
    # hay bitácora de cada cambio
    assert len(informe["bitacora"]) > 0
