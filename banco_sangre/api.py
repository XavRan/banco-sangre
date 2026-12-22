"""API REST (FastAPI) sobre la librería banco_sangre.

Arranque: uvicorn banco_sangre.api:app --reload
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import BancoDeSangre, BancoError, Donante, Unidad, VIDA_UTIL

app = FastAPI(title="Banco de Sangre API", version="1.0.0",
              description="Problema 2 · Desafío Técnico UC CHRISTUS")

# Estado en memoria; datos del paquete si están junto al repo.
_DIR_DATOS = Path(__file__).resolve().parent.parent / "datos"
banco: BancoDeSangre = BancoDeSangre.desde_paquete(_DIR_DATOS) if (_DIR_DATOS / "unidades.csv").exists() \
    else BancoDeSangre(date(2026, 12, 16))

# Códigos DEIS válidos (Norma Técnica N°231, establecimientos del paquete).
_DEIS_VALIDOS: set[int] = set()
if (_DIR_DATOS / "establecimientos.csv").exists():
    import csv as _csv

    with (_DIR_DATOS / "establecimientos.csv").open(newline="", encoding="utf-8-sig") as _f:
        _DEIS_VALIDOS = {int(r["codigo_deis"]) for r in _csv.DictReader(_f)}


class DonacionIn(BaseModel):
    unidad_id: str
    grupo: str = Field(pattern=r"^(O|A|B|AB)[+-]$")
    componente: str = Field(pattern=r"^(globulos_rojos|plaquetas|plasma)$")
    fecha_extraccion: date


class SolicitudIn(BaseModel):
    request_id: str
    establecimiento_deis: int
    paciente_id: str
    tipo_identificador: int = Field(default=7, description="7 = Número de Historia Clínica (N°231)")
    receptor_grupo: str = Field(pattern=r"^(O|A|B|AB)[+-]$")
    componente: str = Field(pattern=r"^(globulos_rojos|plaquetas|plasma)$")
    cantidad: int = Field(gt=0)


class TransfusionIn(BaseModel):
    unidad_id: str


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/unidades")
def listar_unidades(estado: str | None = None, grupo: str | None = None) -> list[dict]:
    return [
        {"unidad_id": u.unidad_id, "grupo": u.grupo, "componente": u.componente,
         "fecha_extraccion": u.fecha_extraccion.isoformat(), "vence": u.vence.isoformat(),
         "estado": u.estado, "reservada_por": u.reservada_por}
        for u in banco.unidades.values()
        if (estado is None or u.estado == estado) and (grupo is None or u.grupo == grupo)
    ]


@app.post("/donaciones", status_code=201)
def registrar_donacion(d: DonacionIn) -> dict:
    u = Unidad(d.unidad_id, d.grupo, d.componente, d.fecha_extraccion, "disponible")
    if d.unidad_id in banco.unidades:
        raise HTTPException(409, f"unidad {d.unidad_id} ya existe")
    banco.agregar_unidad(u)
    return {"unidad_id": u.unidad_id, "vence": u.vence.isoformat(), "estado": u.estado}


@app.post("/solicitudes")
def crear_solicitud(s: SolicitudIn) -> dict:
    if _DEIS_VALIDOS and s.establecimiento_deis not in _DEIS_VALIDOS:
        raise HTTPException(422, f"establecimiento_deis {s.establecimiento_deis} no está en establecimientos.csv (N°231)")
    try:
        return banco.reservar(s.request_id, s.receptor_grupo, s.componente, s.cantidad)
    except BancoError as e:
        raise HTTPException(422, str(e))


@app.post("/transfusiones", status_code=201)
def transfundir(t: TransfusionIn) -> dict:
    try:
        banco.transfundir(t.unidad_id)
        return {"unidad_id": t.unidad_id, "estado": "transfundida"}
    except (KeyError, BancoError) as e:
        raise HTTPException(404 if isinstance(e, KeyError) else 422, str(e))


@app.post("/expirar-reservas")
def expirar() -> dict:
    return {"expiradas": banco.expirar_reservas(datetime.now())}


@app.get("/alertas")
def alertas() -> dict:
    return {
        "vencimiento": banco.alertas_vencimiento(),
        "stock": banco.alertas_stock(),
    }


@app.get("/donantes/convocables/{grupo}")
def convocables(grupo: str) -> list[dict]:
    return banco.donantes_convocables(grupo)


@app.get("/recomendacion-semanal")
def recomendacion() -> list[dict]:
    return banco.recomendacion_semanal()


@app.get("/bitacora")
def bitacora() -> list[dict]:
    return [e.as_dict() for e in banco.bitacora]
