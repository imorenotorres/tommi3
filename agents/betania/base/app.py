"""TOMMI app entry point — Betania municipality agent.

Agent metadata is loaded from config.json by the TOMMI agent runner.
This file must exist for automatic agent discovery.
"""
import json
import os
from pathlib import Path

_cfg_path = Path(__file__).parent / "config.json"
if _cfg_path.exists():
    _c = json.loads(_cfg_path.read_text())
    AGENT_CONFIG = {
        "id":               _c.get("agent_id", os.path.basename(os.path.dirname(__file__))),
        "name":             _c.get("agent_name", "Betania"),
        "type":             "betania",
        "description":      _c.get("description", ""),
        "welcome_message":  _c.get("welcome_message", ""),
        "example_queries":  _c.get("example_queries", []),
        "show_history":     _c.get("show_history", True),
        "prompt_level":     _c.get("prompt_level", "stringent"),
        "reliability_cues": _c.get("reliability_cues", "shown"),
        "public":           True,
    }
