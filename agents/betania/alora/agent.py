"""
Betania — Agente municipal de informacion (plantilla).

Para crear un agente para un municipio concreto:
  1. Copia este directorio con el nombre betania_<municipio>
  2. Edita data/datos.json con la informacion del municipio
  3. Anade documentos de texto en data/docs/
  4. Ajusta config.json (agent_id, agent_name, municipio, welcome_message)
  5. Ajusta prompts.json si necesitas personalizar el comportamiento

No es necesario modificar este archivo.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from base import BaseBetaniaAgent


class Agent(BaseBetaniaAgent):
    _AGENT_FILE = __file__
