"""Punto de entrada CLI: python -m banco_sangre <dir_datos> [-o salida]"""
from . import procesar_paquete  # reutiliza el __main__ de __init__

if __name__ == "__main__":
    import argparse
    import json as _json

    ap = argparse.ArgumentParser(description="Banco de sangre: procesa el paquete de datos del desafío.")
    ap.add_argument("dir_datos", help="carpeta con unidades.csv, solicitudes.jsonl, etc.")
    ap.add_argument("--salida", "-o", default=None, help="carpeta donde escribir informe.json y bitacora.csv")
    args = ap.parse_args()
    inf = procesar_paquete(args.dir_datos, args.salida)
    print(_json.dumps(inf["resumen"], indent=2, ensure_ascii=False))
    print("Alertas stock:", _json.dumps(inf["alertas_stock"], ensure_ascii=False))
