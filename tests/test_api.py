"""Pruebas de la API REST con TestClient (FastAPI in-process)."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from banco_sangre import BancoDeSangre, Unidad
import banco_sangre.api as api_mod
from banco_sangre.api import app

HOY = date(2026, 12, 16)
AHORA = datetime(2026, 12, 16, 8, 0)


def setup_function():
    """Banco limpio con un par de unidades antes de cada test."""
    b = BancoDeSangre(HOY)
    b.agregar_unidad(Unidad("U-API1", "O+", "globulos_rojos", HOY - timedelta(days=2), "disponible"))
    b.agregar_unidad(Unidad("U-API2", "A+", "globulos_rojos", HOY - timedelta(days=5), "disponible"))
    api_mod.banco = b
    api_mod.app.dependency_overrides = {}


client = TestClient(app)


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_donacion_calcula_vencimiento():
    r = client.post("/donaciones", json={
        "unidad_id": "U-NEW", "grupo": "O-", "componente": "globulos_rojos",
        "fecha_extraccion": "2026-12-10"})
    assert r.status_code == 201
    assert r.json()["vence"] == "2027-01-21"  # 42 días


def test_donacion_duplicada_409():
    r = client.post("/donaciones", json={
        "unidad_id": "U-API1", "grupo": "O+", "componente": "globulos_rojos",
        "fecha_extraccion": "2026-12-10"})
    assert r.status_code == 409


def test_solicitud_reserva_y_idempotente():
    r = client.post("/solicitudes", json={
        "request_id": "REQ-API1", "establecimiento_deis": 999003, "paciente_id": "PAC-1",
        "receptor_grupo": "O+", "componente": "globulos_rojos", "cantidad": 1})
    assert r.status_code == 200
    assert r.json()["reservadas"] == ["U-API1"]
    r2 = client.post("/solicitudes", json={
        "request_id": "REQ-API1", "establecimiento_deis": 999003, "paciente_id": "PAC-1",
        "receptor_grupo": "O+", "componente": "globulos_rojos", "cantidad": 1})
    assert r2.json()["idempotente"] is True


def test_solicitud_imposible_422():
    r = client.post("/solicitudes", json={
        "request_id": "REQ-API2", "establecimiento_deis": 999003, "paciente_id": "PAC-2",
        "receptor_grupo": "AB-", "componente": "globulos_rojos", "cantidad": 5})
    assert r.status_code == 422
    assert "sin unidades compatibles" in r.json()["detail"]


def test_solicitud_deis_invalido_422():
    r = client.post("/solicitudes", json={
        "request_id": "REQ-API4", "establecimiento_deis": 123456, "paciente_id": "PAC-3",
        "receptor_grupo": "O+", "componente": "globulos_rojos", "cantidad": 1})
    assert r.status_code == 422
    assert "establecimiento_deis" in r.json()["detail"]


def test_transfusion_y_bitacora():
    client.post("/solicitudes", json={
        "request_id": "REQ-API3", "establecimiento_deis": 999003, "paciente_id": "PAC-4",
        "receptor_grupo": "O+", "componente": "globulos_rojos", "cantidad": 1})
    r = client.post("/transfusiones", json={"unidad_id": "U-API1"})
    assert r.status_code == 201
    bit = client.get("/bitacora").json()
    assert any(e["estado_nuevo"] == "transfundida" for e in bit)


def test_transfusion_inexistente_404():
    assert client.post("/transfusiones", json={"unidad_id": "U-NOPE"}).status_code == 404


def test_validacion_grupo_invalido_422():
    r = client.post("/solicitudes", json={
        "request_id": "REQ-BAD", "establecimiento_deis": 999003, "paciente_id": "PAC-5",
        "receptor_grupo": "C+", "componente": "globulos_rojos", "cantidad": 1})
    assert r.status_code == 422  # validación pydantic
