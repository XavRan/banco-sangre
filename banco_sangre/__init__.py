"""Banco de sangre: inventario, reservas, vencimientos y alertas.

Solución al Problema 2 del Desafío Técnico UC CHRISTUS.
Librería pura (stdlib) + capa FastAPI opcional.
Fecha de referencia del paquete de datos: 2026-12-16.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

# ---------------------------------------------------------------- constantes

# Vida útil en días desde la extracción (valores del enunciado, no norma técnica).
VIDA_UTIL = {"globulos_rojos": 42, "plaquetas": 5, "plasma": 365}

# Estados válidos de una unidad y transiciones permitidas.
# disponible -> reservada -> transfundida; disponible|reservada -> descartada.
TRANSICIONES = {
    "disponible": {"reservada", "transfundida", "descartada"},
    "reservada": {"transfundida", "disponible", "descartada"},
    "transfundida": set(),  # estado final
    "descartada": set(),    # estado final
}

# Compatibilidad ABO de glóbulos rojos (reglas simplificadas del enunciado).
GRUPOS_ABO = ["O", "A", "B", "AB"]
_RECIBE_ABO = {"O": {"O"}, "A": {"A", "O"}, "B": {"B", "O"}, "AB": {"A", "B", "AB", "O"}}

HORAS_RESERVA = 24  # una reserva no usada en 24 h vuelve a disponible
DIAS_ELEGIBILIDAD = 90  # donante elegible si su última donación fue hace >= 90 días


def split_grupo(grupo: str) -> tuple[str, str]:
    """'O+' -> ('O', '+')."""
    return grupo[:-1], grupo[-1]


def compatibles(receptor: str) -> set[str]:
    """Grupos de unidad que puede recibir `receptor` (glóbulos rojos)."""
    abo, rh = split_grupo(receptor)
    out = set()
    for u_abo in _RECIBE_ABO[abo]:
        for u_rh in (["-", "+"] if rh == "+" else ["-"]):
            out.add(u_abo + u_rh)
    return out


def vencimiento(componente: str, extraccion: date) -> date:
    return extraccion + timedelta(days=VIDA_UTIL[componente])


# ---------------------------------------------------------------- modelos


@dataclass
class Unidad:
    unidad_id: str
    grupo: str
    componente: str
    fecha_extraccion: date
    estado: str = "disponible"
    vence: date = field(init=False)
    reservada_por: str | None = None  # request_id con la reserva activa
    reservada_hasta: datetime | None = None

    def __post_init__(self) -> None:
        if isinstance(self.fecha_extraccion, str):
            self.fecha_extraccion = date.fromisoformat(self.fecha_extraccion)
        self.vence = vencimiento(self.componente, self.fecha_extraccion)

    def vencida(self, hoy: date) -> bool:
        return self.vence < hoy


@dataclass
class Donante:
    donante_id: str
    grupo: str
    fecha_ultima_donacion: date
    diferido: bool

    def __post_init__(self) -> None:
        if isinstance(self.fecha_ultima_donacion, str):
            self.fecha_ultima_donacion = date.fromisoformat(self.fecha_ultima_donacion)
        if isinstance(self.diferido, str):
            self.diferido = self.diferido.strip().lower() in ("si", "sí", "true", "1")

    def elegible(self, hoy: date) -> bool:
        return not self.diferido and (hoy - self.fecha_ultima_donacion).days >= DIAS_ELEGIBILIDAD


@dataclass
class Evento:
    """Bitácora inmutable de cada cambio de estado (registro auditables)."""
    fecha_hora: datetime
    unidad_id: str
    estado_anterior: str
    estado_nuevo: str
    motivo: str  # 'reserva REQ-x' | 'transfusion' | 'descarte_vencido' | 'expira_reserva' | 'alta'

    def as_dict(self) -> dict:
        return {
            "fecha_hora": self.fecha_hora.isoformat(timespec="seconds"),
            "unidad_id": self.unidad_id,
            "estado_anterior": self.estado_anterior,
            "estado_nuevo": self.estado_nuevo,
            "motivo": self.motivo,
        }


# ---------------------------------------------------------------- excepciones


class BancoError(Exception):
    """Error de negocio: la operación se rechaza."""


class TransicionInvalida(BancoError):
    pass


class ReservaRechazada(BancoError):
    pass


# ---------------------------------------------------------------- núcleo


class BancoDeSangre:
    """Inventario con reserva idempotente, FEFO y priorización de grupos.

    Concurrencia: un lock por instancia protege reserva/descarte; el estado
    vive en memoria (suficiente para el desafío; en producción, DB con
    row locking / transacciones).
    """

    def __init__(self, fecha_referencia: date, umbrales: dict | None = None):
        self.hoy = fecha_referencia
        self.unidades: dict[str, Unidad] = {}
        self.donantes: dict[str, Donante] = {}
        self.umbrales = umbrales or {}
        self.bitacora: list[Evento] = []
        self._reservas: dict[str, list[str]] = {}  # request_id -> [unidad_id]
        self._lock = threading.Lock()

    # -- carga -----------------------------------------------------------

    def agregar_unidad(self, u: Unidad) -> None:
        self.unidades[u.unidad_id] = u

    def agregar_donante(self, d: Donante) -> None:
        self.donantes[d.donante_id] = d

    @classmethod
    def desde_paquete(cls, dir_datos: str | Path, fecha_referencia: date | None = None) -> "BancoDeSangre":
        """Carga unidades.csv, donantes.csv y umbrales.json del paquete."""
        import csv

        p = Path(dir_datos)
        if fecha_referencia is None:
            fecha_referencia = date.fromisoformat(
                json.loads((p / "ejemplos_aceptacion.json").read_text())["fecha_referencia"]
            )
        umb = json.loads((p / "umbrales.json").read_text())
        banco = cls(fecha_referencia, umb)

        with (p / "unidades.csv").open(newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                banco.agregar_unidad(
                    Unidad(row["unidad_id"], row["grupo"], row["componente"], row["fecha_extraccion"], row["estado"])
                )
        with (p / "donantes.csv").open(newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                banco.agregar_donante(
                    Donante(row["donante_id"], row["grupo"], row["fecha_ultima_donacion"], row["diferido"])
                )
        return banco

    # -- máquina de estados ----------------------------------------------

    def _cambiar_estado(self, u: Unidad, nuevo: str, motivo: str, ahora: datetime) -> None:
        if nuevo not in TRANSICIONES.get(u.estado, set()):
            raise TransicionInvalida(f"{u.unidad_id}: {u.estado} -> {nuevo} no permitida")
        anterior = u.estado
        u.estado = nuevo
        self.bitacora.append(Evento(ahora, u.unidad_id, anterior, nuevo, motivo))

    def _descartar_si_vencida(self, u: Unidad, ahora: datetime) -> bool:
        """Descarta en el acto una unidad vencida al evaluarla."""
        if u.vencida(self.hoy) and u.estado in ("disponible", "reservada"):
            motivo = "descarte_vencido"
            self._cambiar_estado(u, "descartada", motivo, ahora)
            return True
        return False

    def expirar_reservas(self, ahora: datetime) -> int:
        """Reservas con más de 24 h: vuelven a disponible. Devuelve cuántas."""
        n = 0
        with self._lock:
            for u in self.unidades.values():
                if (
                    u.estado == "reservada"
                    and u.reservada_hasta is not None
                    and ahora >= u.reservada_hasta
                ):
                    self._cambiar_estado(u, "disponible", "expira_reserva", ahora)
                    u.reservada_por = None
                    u.reservada_hasta = None
                    n += 1
        return n

    # -- reserva ----------------------------------------------------------

    def _candidatas(self, receptor: str, componente: str) -> list[Unidad]:
        """Candidatas ordenadas por prioridad (reglas del enunciado).

        1. Grupo idéntico al receptor.
        2. Compatibles que no sean O-.
        3. O- al final.
        A igual criterio, primero la que vence antes (FEFO).
        """
        ok = compatibles(receptor)
        cands = [
            u
            for u in self.unidades.values()
            if u.estado == "disponible"
            and u.componente == componente
            and u.grupo in ok
        ]
        def prioridad(u: Unidad) -> tuple[int, date]:
            if u.grupo == receptor:
                nivel = 0
            elif u.grupo != "O-":
                nivel = 1
            else:
                nivel = 2
            return (nivel, u.vence)
        cands.sort(key=prioridad)
        return cands

    def reservar(self, request_id: str, receptor_grupo: str, componente: str,
                cantidad: int, ahora: datetime | None = None) -> dict:
        """Reserva `cantidad` unidades para la solicitud. Idempotente por request_id.

        Levanta ReservaRechazada si no hay unidades compatibles suficientes
        (la reserva es atómica: no deja unidades tomadas a medias).
        """
        ahora = ahora or datetime.combine(self.hoy, datetime.min.time())
        with self._lock:
            if request_id in self._reservas:
                return {"request_id": request_id, "reservadas": self._reservas[request_id],
                        "idempotente": True}
            # descartar vencidas antes de elegir (CA6)
            for u in self.unidades.values():
                self._descartar_si_vencida(u, ahora)
            cands = self._candidatas(receptor_grupo, componente)
            if len(cands) < cantidad:
                raise ReservaRechazada(
                    f"sin unidades compatibles: hay {len(cands)}, se piden {cantidad}"
                )
            elegidas = cands[:cantidad]
            for u in elegidas:
                self._cambiar_estado(u, "reservada", f"reserva {request_id}", ahora)
                u.reservada_por = request_id
                u.reservada_hasta = ahora + timedelta(hours=HORAS_RESERVA)
            self._reservas[request_id] = [u.unidad_id for u in elegidas]
            return {"request_id": request_id, "reservadas": [u.unidad_id for u in elegidas],
                    "idempotente": False}

    def transfundir(self, unidad_id: str, ahora: datetime | None = None) -> None:
        ahora = ahora or datetime.combine(self.hoy, datetime.min.time())
        with self._lock:
            u = self.unidades[unidad_id]
            if u.vencida(self.hoy):
                self._descartar_si_vencida(u, ahora)
                raise BancoError(f"{unidad_id}: vencida, no se puede transfundir")
            self._cambiar_estado(u, "transfundida", "transfusion", ahora)

    # -- alertas -----------------------------------------------------------

    def alertas_vencimiento(self, dias: dict[str, int] | None = None) -> list[dict]:
        """Unidades disponibles/reservadas que vencen dentro del umbral por componente."""
        dias = dias or self.umbrales.get("alerta_vencimiento_dias", {})
        out = []
        for u in self.unidades.values():
            if u.estado not in ("disponible", "reservada"):
                continue
            d = (u.vence - self.hoy).days
            lim = dias.get(u.componente)
            if lim is not None and 0 <= d <= lim:
                out.append({
                    "unidad_id": u.unidad_id, "grupo": u.grupo,
                    "componente": u.componente, "vence": u.vence.isoformat(),
                    "dias_restantes": d,
                })
        out.sort(key=lambda a: (a["dias_restantes"], a["unidad_id"]))
        return out

    def stock_disponible(self, grupo: str, componente: str = "globulos_rojos") -> int:
        return sum(
            1
            for u in self.unidades.values()
            if u.estado == "disponible"
            and u.grupo == grupo
            and u.componente == componente
            and not u.vencida(self.hoy)
        )

    def alertas_stock(self) -> list[dict]:
        """Grupos de glóbulos rojos con stock disponible bajo su umbral."""
        umb = self.umbrales.get("umbral_stock_disponible_por_grupo", {})
        out = []
        for grupo, umbral in umb.items():
            stock = self.stock_disponible(grupo)
            if stock < umbral:
                out.append({"grupo": grupo, "stock": stock, "umbral": umbral})
        return out

    def donantes_convocables(self, grupo: str) -> list[dict]:
        """Elegibles del grupo, primero quien lleva más tiempo sin donar."""
        elegibles = [d for d in self.donantes.values() if d.grupo == grupo and d.elegible(self.hoy)]
        elegibles.sort(key=lambda d: d.fecha_ultima_donacion)  # más antiguo primero
        return [
            {"donante_id": d.donante_id, "grupo": d.grupo,
             "ultima_donacion": d.fecha_ultima_donacion.isoformat(),
             "dias_sin_donar": (self.hoy - d.fecha_ultima_donacion).days}
            for d in elegibles
        ]

    # -- recomendación semanal (puntaje "suma si…") -------------------------

    def recomendacion_semanal(self, horizonte_dias: int = 7) -> list[dict]:
        """Cuántas unidades de glóbulos rojos pedir esta semana por grupo.

        Necesidad = déficit respecto al umbral (stock bajo umbral)
                  + unidades disponibles que vencen dentro del horizonte
                    (habrá que reponerlas) + demanda esperada de la semana.

        Demanda esperada: el paquete trae un solo día de solicitudes
        (2026-12-16), así que se usa ese día como demanda diaria observada
        y se proyecta linealmente al horizonte, prorrateada por grupo según
        el mix histórico. Es una heurística explícita: con más historia se
        reemplaza por un promedio móvil o estacionalidad.
        """
        umb = self.umbrales.get("umbral_stock_disponible_por_grupo", {})
        # demanda histórica por grupo (del paquete de solicitudes, si fue cargado)
        demanda_grupo = getattr(self, "demanda_por_grupo", {}) or {}
        total_solicitudes = getattr(self, "demanda_total", 0)
        dias_datos = getattr(self, "demanda_dias", 1) or 1
        out = []
        for grupo, umbral in umb.items():
            stock = self.stock_disponible(grupo)
            deficit = max(0, umbral - stock)
            vencen = sum(
                1
                for u in self.unidades.values()
                if u.estado == "disponible"
                and u.grupo == grupo
                and u.componente == "globulos_rojos"
                and 0 <= (u.vence - self.hoy).days <= horizonte_dias
            )
            share = (demanda_grupo.get(grupo, 0) / total_solicitudes) if total_solicitudes else 0
            demanda = round(share * (total_solicitudes / dias_datos) * horizonte_dias)
            sugerido = max(0, deficit + vencen + demanda)
            out.append({
                "grupo": grupo, "stock_disponible": stock, "umbral": umbral,
                "deficit_umbral": deficit, "vencen_en_{h}d".format(h=horizonte_dias): vencen,
                "demanda_esperada": demanda, "sugerido_pedir": sugerido,
            })
        out.sort(key=lambda r: -r["sugerido_pedir"])
        return out

    def registrar_demanda(self, solicitudes: list[dict]) -> None:
        """Guarda demanda histórica por grupo (para recomendacion_semanal).

        Deduplica por request_id: las réplicas idempotentes no son demanda nueva.
        """
        from collections import Counter

        vistos = set()
        por_grupo = Counter()
        fechas = []
        for s in solicitudes:
            if s.get("request_id") in vistos:
                continue
            vistos.add(s["request_id"])
            if s.get("componente") == "globulos_rojos":
                por_grupo[s["receptor_grupo"]] += s.get("cantidad", 1)
                fechas.append(datetime.strptime(s["fecha_hora"], "%Y-%m-%d %H:%M"))
        self.demanda_por_grupo = dict(por_grupo)
        self.demanda_total = sum(por_grupo.values())
        span = (max(fechas) - min(fechas)).days if fechas else 0
        self.demanda_dias = max(1, span + 1)


# ---------------------------------------------------------------- CLI


def procesar_paquete(dir_datos: str | Path, dir_salida: str | Path | None = None) -> dict:
    """Demo end-to-end: carga el paquete, procesa solicitudes, genera informes."""
    import csv

    p = Path(dir_datos)
    banco = BancoDeSangre.desde_paquete(p)
    solicitudes = [json.loads(l) for l in (p / "solicitudes.jsonl").read_text().splitlines() if l.strip()]
    banco.registrar_demanda(solicitudes)

    resultados = []
    for s in solicitudes:
        rec = dict(s)
        try:
            r = banco.reservar(
                s["request_id"], s["receptor_grupo"], s["componente"], s["cantidad"],
                ahora=datetime.strptime(s["fecha_hora"], "%Y-%m-%d %H:%M"),
            )
            rec.update({"estado": "ok", "reservadas": r["reservadas"], "idempotente": r["idempotente"]})
        except BancoError as e:
            rec.update({"estado": "rechazada", "motivo": str(e)})
        resultados.append(rec)

    informe = {
        "fecha_referencia": banco.hoy.isoformat(),
        "resumen": {
            "solicitudes": len(solicitudes),
            "unicas": len({s["request_id"] for s in solicitudes}),
            "procesadas_ok": sum(1 for r in resultados if r["estado"] == "ok" and not r.get("idempotente")),
            "idempotentes_ignoradas": sum(1 for r in resultados if r.get("idempotente")),
            "rechazadas": sum(1 for r in resultados if r["estado"] == "rechazada"),
        },
        "solicitudes": resultados,
        "alertas_vencimiento": banco.alertas_vencimiento(),
        "alertas_stock": banco.alertas_stock(),
        "convocatoria_donantes": {
            a["grupo"]: banco.donantes_convocables(a["grupo"]) for a in banco.alertas_stock()
        },
        "recomendacion_semanal": banco.recomendacion_semanal(),
        "bitacora": [e.as_dict() for e in banco.bitacora],
    }
    if dir_salida:
        out = Path(dir_salida)
        out.mkdir(parents=True, exist_ok=True)
        (out / "informe.json").write_text(json.dumps(informe, indent=2, ensure_ascii=False))
        with (out / "bitacora.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["fecha_hora", "unidad_id", "estado_anterior", "estado_nuevo", "motivo"])
            for e in banco.bitacora:
                w.writerow([e.fecha_hora.isoformat(timespec="seconds"), e.unidad_id,
                            e.estado_anterior, e.estado_nuevo, e.motivo])
    return informe


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Banco de sangre: procesa el paquete de datos del desafío.")
    ap.add_argument("dir_datos", help="carpeta con unidades.csv, solicitudes.jsonl, etc.")
    ap.add_argument("--salida", "-o", default=None, help="carpeta donde escribir informe.json y bitacora.csv")
    args = ap.parse_args()
    inf = procesar_paquete(args.dir_datos, args.salida)
    print(json.dumps(inf["resumen"], indent=2, ensure_ascii=False))
    print("Alertas stock:", json.dumps(inf["alertas_stock"], ensure_ascii=False))
