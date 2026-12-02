"""StructuredDataMixin - Canal de recuperacion de datos estructurados para BaseBetaniaAgent.

Carga datos.json del directorio del agente y proporciona _lookup_structured(query)
que busca por solapamiento de palabras clave y devuelve las secciones relevantes
como texto formateado con informacion de fiabilidad (fuente y fecha).

Esquema esperado de datos.json:
{
  "municipio": "Nombre del municipio",
  "_meta": {"created": "YYYY-MM", "author": "..."},
  "seccion": {
    "_label": "Etiqueta visible",
    "_keywords": ["palabra1", "palabra2", ...],
    "_updated": "YYYY-MM",
    "_source": "Fuente del dato",
    "campo": "valor",
    "lista": [{"nombre": "X", "campo": "valor"}, ...]
  }
}
"""

import json
import os
import re
from datetime import date


_WORD_RE = re.compile(r"[a-zA-Z\u00C0-\u024F]{3,}")

_STOP_ES = frozenset(
    "que con para por los las del una uno como este esta sus "
    "hay mas tambien pero desde donde cuando cuanto cuantos cuantas "
    "cual que como donde quien tiene tienen hay esta estan son "
    "fue fueron era eran ser estar tener del sobre entre".split()
)


def _tokenize(text: str) -> set[str]:
    """Tokeniza texto en minusculas eliminando stopwords."""
    # Normalize accents for matching
    import unicodedata
    normalized = unicodedata.normalize("NFD", text.lower())
    normalized = "".join(c for c in normalized if unicodedata.category(c) != "Mn")
    words = _WORD_RE.findall(normalized)
    return {w for w in words if w not in _STOP_ES and len(w) >= 3}


def _format_value(key: str, val) -> list[str]:
    """Convierte un campo del JSON a lineas de texto legible."""
    lines = []
    if isinstance(val, list):
        if not val:
            return []
        if isinstance(val[0], dict):
            for item in val:
                name = item.get("nombre") or item.get("name") or ""
                rest_parts = []
                for ik, iv in item.items():
                    if ik in ("nombre", "name"):
                        continue
                    if isinstance(iv, (dict, list)):
                        rest_parts.append(f"{ik}: {json.dumps(iv, ensure_ascii=False)}")
                    else:
                        rest_parts.append(f"{ik}: {iv}")
                entry = f"  - {name}" if name else "  -"
                if rest_parts:
                    entry += " (" + "; ".join(rest_parts) + ")"
                lines.append(entry)
        else:
            lines.append(f"{key}: {', '.join(str(x) for x in val)}")
    elif isinstance(val, dict):
        lines.append(f"{key}:")
        for sk, sv in val.items():
            lines.append(f"  {sk}: {sv}")
    else:
        lines.append(f"{key}: {val}")
    return lines


def _section_to_text(label: str, section: dict) -> str:
    """Serializa una seccion del JSON a texto estructurado legible."""
    source = section.get("_source", "")
    updated = section.get("_updated", "")

    header_parts = [label]
    if source:
        header_parts.append(f"Fuente: {source}")
    if updated:
        header_parts.append(f"Actualizado: {updated}")
    lines = ["[" + " | ".join(header_parts) + "]"]

    for k, v in section.items():
        if k.startswith("_"):
            continue
        lines.extend(_format_value(k, v))

    return "\n".join(lines)


def _months_since(updated: str) -> int:
    """Devuelve los meses transcurridos desde la fecha YYYY-MM."""
    try:
        year, month = updated.split("-")[:2]
        data_date = date(int(year), int(month), 1)
        today = date.today()
        return (today.year - data_date.year) * 12 + (today.month - data_date.month)
    except Exception:
        return -1


class StructuredDataMixin:
    """Mixin para carga y consulta de datos estructurados (datos.json).

    Debe preceder a BaseRAGAgent en el MRO:
        class Agent(StructuredDataMixin, SimpleVectorlessMixin, SimpleRAGMixin, BaseRAGAgent):
            _AGENT_FILE = __file__
    """

    _structured_data: dict = None

    def _post_init(self):
        """Carga datos.json al iniciar el agente."""
        super()._post_init()
        self._load_structured_data()

    def _load_structured_data(self):
        datos_path = os.path.join(self._agent_dir, "data", "datos.json")
        if os.path.exists(datos_path):
            try:
                with open(datos_path, "r", encoding="utf-8") as f:
                    self._structured_data = json.load(f)
                municipio = self._structured_data.get("municipio", "desconocido")
                secciones = sum(
                    1 for k in self._structured_data
                    if not k.startswith("_") and k != "municipio"
                )
                print(f"Datos estructurados cargados: {municipio} ({secciones} secciones)")
            except Exception as e:
                print(f"Warning: No se pudo cargar datos.json: {e}")
                self._structured_data = {}
        else:
            self._structured_data = {}

    def _lookup_structured(self, query: str) -> tuple[str, bool]:
        """Busca secciones relevantes en los datos estructurados por solapamiento de keywords.

        Returns:
            (texto_formateado, encontrado): texto con los datos encontrados y flag booleano.
        """
        if not self._structured_data:
            return "", False

        query_tokens = _tokenize(query)
        matched_parts = []
        warnings = []

        for section_key, section_val in self._structured_data.items():
            if section_key.startswith("_") or section_key == "municipio":
                continue
            if not isinstance(section_val, dict):
                continue

            raw_keywords = section_val.get("_keywords", [])
            # Normalize keywords for accent-insensitive matching
            import unicodedata
            kw_normalized = set()
            for kw in raw_keywords:
                n = unicodedata.normalize("NFD", kw.lower())
                n = "".join(c for c in n if unicodedata.category(c) != "Mn")
                kw_normalized.add(n)

            # Match exacto o por prefijo (ej: "comercios" ↔ "comercio")
            def _prefix_match(qt_set, kw_set, min_len=4):
                for qt in qt_set:
                    for kw in kw_set:
                        shortest = min(len(qt), len(kw))
                        if shortest >= min_len and (qt.startswith(kw) or kw.startswith(qt)):
                            return True
                return False

            if (query_tokens & kw_normalized) or _prefix_match(query_tokens, kw_normalized):
                label = section_val.get("_label", section_key)
                text = _section_to_text(label, section_val)
                matched_parts.append(text)

                # Freshness check
                updated = section_val.get("_updated", "")
                months = _months_since(updated)
                if months < 0:
                    warnings.append(f"Aviso: fecha de actualizacion desconocida en '{label}'.")
                elif months > 12:
                    warnings.append(
                        f"Aviso: los datos de '{label}' se actualizaron hace {months} meses "
                        f"y pueden estar desactualizados."
                    )

        if not matched_parts:
            return "", False

        result = "\n\n".join(matched_parts)
        if warnings:
            result += "\n\n" + "\n".join(warnings)
        return result, True

    def reload_structured_data(self):
        """Recarga datos.json en caliente sin reiniciar el agente."""
        self._load_structured_data()
        return bool(self._structured_data)

    @property
    def municipio_name(self) -> str:
        """Nombre del municipio tal como figura en datos.json."""
        if self._structured_data:
            return self._structured_data.get("municipio", "")
        return ""
