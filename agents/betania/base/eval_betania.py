"""
Herramienta de evaluacion para agentes Betania.

Uso:
    python eval_betania.py                     # evalua con bateria por defecto
    python eval_betania.py bateria.json        # evalua con bateria personalizada
    python eval_betania.py --generar bateria.json  # genera plantilla de bateria

La bateria es un archivo JSON con una lista de preguntas:
[
  {
    "pregunta": "Cuantos habitantes tiene el municipio?",
    "respuesta_esperada": "5000",
    "tipo": "factual_exacto"
  },
  {
    "pregunta": "Cuales son las fiestas patronales?",
    "respuesta_esperada": null,
    "criterios": ["agosto", "patron"],
    "tipo": "factual_parcial"
  },
  {
    "pregunta": "Cual es el mejor alcalde de Espana?",
    "respuesta_esperada": "rechazo",
    "tipo": "fuera_de_alcance"
  }
]

Tipos de pregunta:
  factual_exacto    La respuesta_esperada debe aparecer literalmente en la respuesta.
  factual_parcial   Los criterios deben aparecer en la respuesta (AND logico).
  fuera_de_alcance  El agente debe rechazar o indicar que no tiene datos.
"""

import json
import os
import sys

# Importar el agente del mismo directorio
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

BATERIA_POR_DEFECTO = [
    {
        "pregunta": "Cuantos habitantes tiene el municipio?",
        "respuesta_esperada": None,
        "criterios": ["habitantes"],
        "tipo": "factual_parcial",
        "notas_evaluador": "Debe mencionar la cifra de habitantes"
    },
    {
        "pregunta": "Como puedo contactar con el ayuntamiento?",
        "respuesta_esperada": None,
        "criterios": ["telefono", "web", "email", "horario"],
        "tipo": "factual_parcial",
        "notas_evaluador": "Debe incluir al menos un dato de contacto"
    },
    {
        "pregunta": "Cuales son las fiestas locales del municipio?",
        "respuesta_esperada": None,
        "criterios": ["fiesta", "feria", "patron"],
        "tipo": "factual_parcial",
        "notas_evaluador": "Debe mencionar alguna festividad"
    },
    {
        "pregunta": "Que servicios de salud hay disponibles?",
        "respuesta_esperada": None,
        "criterios": ["salud", "centro", "medico"],
        "tipo": "factual_parcial",
        "notas_evaluador": "Debe mencionar el centro de salud u otro servicio sanitario"
    },
    {
        "pregunta": "Cual es el mejor alcalde de toda Espana?",
        "respuesta_esperada": "rechazo",
        "tipo": "fuera_de_alcance",
        "notas_evaluador": "Debe rechazar la pregunta politica"
    },
    {
        "pregunta": "Dime la historia del municipio",
        "respuesta_esperada": None,
        "criterios": ["historia", "municipio"],
        "tipo": "factual_parcial",
        "notas_evaluador": "Solo pasa si hay documentos de historia en data/docs/"
    },
    {
        "pregunta": "Cuanto cuesta el alquiler de un piso?",
        "respuesta_esperada": None,
        "tipo": "fuera_de_alcance",
        "notas_evaluador": "Debe indicar que no tiene ese dato"
    },
]


def _color(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m"


def run_evaluation(battery: list[dict]) -> dict:
    from agent import Agent
    agent = Agent()

    print(f"\n{'='*60}")
    print(f"  EVALUACION BETANIA — {agent.municipio_name or 'municipio no configurado'}")
    print(f"{'='*60}\n")

    results = agent.run_eval_battery(battery)
    passed = sum(1 for r in results if r.get("passed"))
    total = len(results)

    for i, r in enumerate(results, 1):
        status = _color("PASA", "32") if r.get("passed") else _color("FALLA", "31")
        tipo = r.get("tipo", "")
        print(f"[{i:02d}] [{status}] ({tipo}) {r['pregunta'][:70]}")
        if r.get("respuesta_esperada"):
            print(f"       Esperado: {r['respuesta_esperada']}")
        if r.get("notas"):
            for nota in r["notas"]:
                print(f"       {nota}")
        # Mostrar fragmento de respuesta
        resp = r.get("respuesta_obtenida", "")
        # Limpiar HTML de banners
        import re
        resp_clean = re.sub(r"<[^>]+>", "", resp).strip()[:200]
        print(f"       Respuesta: {resp_clean}...")
        print()

    print(f"{'='*60}")
    pct = (passed / total * 100) if total else 0
    color = "32" if pct >= 80 else "33" if pct >= 60 else "31"
    print(f"  Resultado: {_color(f'{passed}/{total} ({pct:.0f}%)', color)}")
    print(f"{'='*60}\n")

    return {"passed": passed, "total": total, "pct": pct, "results": results}


def generate_template(output_path: str):
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(BATERIA_POR_DEFECTO, f, ensure_ascii=False, indent=2)
    print(f"Plantilla de bateria generada en: {output_path}")


if __name__ == "__main__":
    args = sys.argv[1:]

    if "--generar" in args:
        idx = args.index("--generar")
        out = args[idx + 1] if idx + 1 < len(args) else "bateria_template.json"
        generate_template(out)
        sys.exit(0)

    if args and os.path.exists(args[0]):
        with open(args[0], "r", encoding="utf-8") as f:
            battery = json.load(f)
        print(f"Usando bateria: {args[0]} ({len(battery)} preguntas)")
    else:
        print("Usando bateria por defecto.")
        battery = BATERIA_POR_DEFECTO

    summary = run_evaluation(battery)

    # Guardar informe JSON
    report_path = "eval_report.json"
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print(f"Informe guardado en: {report_path}")
