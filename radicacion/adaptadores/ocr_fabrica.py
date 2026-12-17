"""Construye el OCR y el lector de regiones según la configuración (`RAD_PROVEEDOR_OCR`, `RAD_VISION_REGIONES`)."""
from __future__ import annotations

from radicacion.config import RAIZ, Config
from radicacion.puertos import OCR, LectorRegiones


def construir_ocr(cfg: Config) -> OCR:
    """tesseract (por defecto, local y gratuito) | documentai (opcional, de pago) | simulado (desarrollo)."""
    if cfg.proveedor_ocr == "tesseract":
        from radicacion.adaptadores.ocr_tesseract import OCRTesseract

        return OCRTesseract(cfg.ruta_tesseract, cfg.idioma_tesseract, cfg.timeout_ocr_s)
    if cfg.proveedor_ocr == "documentai":
        from radicacion.adaptadores.ocr_documentai import construir_desde_config

        return construir_desde_config(cfg)
    if cfg.proveedor_ocr == "simulado":
        from radicacion.adaptadores.ocr_simulado import OCRSimulado

        return OCRSimulado(RAIZ / "muestras")
    raise ValueError(f"RAD_PROVEEDOR_OCR desconocido: {cfg.proveedor_ocr}")


def construir_vision(cfg: Config) -> LectorRegiones | None:
    """Gemini sobre recortes dudosos solo si `RAD_VISION_REGIONES=true` y hay proyecto de GCP."""
    if not cfg.vision_regiones:
        return None
    if not cfg.genai_configurado:
        raise ValueError("RAD_VISION_REGIONES requiere GEMINI_API_KEY o RAD_PROYECTO_GCP")
    from radicacion.adaptadores.vision_gemini import VisionGemini

    return VisionGemini(cfg.modelo_ia, cfg.proyecto_gcp, cfg.region_gcp, cfg.timeout_ia_s, clave_api=cfg.clave_gemini)
