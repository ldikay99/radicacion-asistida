"""El servicio se prueba igual en un solo equipo y en la nube; lo segundo, solo contra emuladores locales."""
from __future__ import annotations

import os
import uuid

import pytest


@pytest.fixture(params=["sqlite", "firestore"])
def servicio_en(request, monkeypatch):
    if request.param == "firestore":
        if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
            pytest.skip("requiere el emulador de Firestore (infra/emuladores.sh)")
        monkeypatch.setenv("RAD_SERVICIO_REGISTRO", "firestore")
        monkeypatch.setenv("RAD_PROYECTO_GCP", f"prueba-{uuid.uuid4().hex[:12]}")
        if os.environ.get("STORAGE_EMULATOR_HOST"):
            from google.cloud import storage
            bucket = f"prueba-{uuid.uuid4().hex[:12]}"
            storage.Client(project="prueba").create_bucket(bucket)
            monkeypatch.setenv("RAD_SERVICIO_BUCKET", bucket)
    return request.param
