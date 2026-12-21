"""
Sami — Assistant de soutien pedagogique pour enseignants avec des eleves autistes.

Niveaux de fiabilite:
  - Vert  : reponse programmatique depuis reglementation.json (sans IA)
  - Jaune : reponse LLM basee sur le guide TSA (contexte BM25 trouve dans les docs)
  - Rouge : reponse LLM generale (aucun contexte pertinent dans les docs)
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from base import BaseRAGAgent, SimpleRAGMixin
from base.simple_vectorless_mixin import SimpleVectorlessMixin

# ---------------------------------------------------------------------------
# Banners — French labels (overrides the default English "AI Commentary")
# ---------------------------------------------------------------------------

_BANNER_STYLE = 'padding:8px 12px;margin:6px 0;border-radius:4px;font-size:0.9em;'


def _banner_green():
    return (
        f'<div style="background-color:#d4edda;border-left:4px solid #28a745;{_BANNER_STYLE}">'
        '\U0001F7E2 <strong>Donn\u00e9es v\u00e9rifi\u00e9es</strong>'
        ' \u2014 Texte r\u00e9glementaire officiel, sans IA.'
        '</div>\n\n'
    )


def _banner_yellow():
    return (
        f'<div style="background-color:#fff3cd;border-left:4px solid #ffc107;{_BANNER_STYLE}">'
        '\U0001F7E1 <strong>IA document\u00e9e</strong>'
        ' \u2014 R\u00e9ponse bas\u00e9e sur le guide pratique TSA.'
        '</div>\n\n'
    )


def _banner_red():
    return (
        f'<div style="background-color:#f8d7da;border-left:4px solid #dc3545;{_BANNER_STYLE}">'
        '\U0001F534 <strong>IA g\u00e9n\u00e9rale</strong>'
        ' \u2014 Sujet non couvert par le guide. V\u00e9rifiez aupr\u00e8s de sp\u00e9cialistes TSA.'
        '</div>\n\n'
    )


# ---------------------------------------------------------------------------
# Regulatory data
# ---------------------------------------------------------------------------

_REG_PATH = os.path.join(os.path.dirname(__file__), "data", "reglementation.json")
_REGLEMENTATION: dict = {}
if os.path.exists(_REG_PATH):
    with open(_REG_PATH, "r", encoding="utf-8") as _f:
        _REGLEMENTATION = json.load(_f)

_REG_SPECIFIC_KEYWORDS: dict[str, list[str]] = {
    "crpd_article_24": [
        "cdph", "crpd", "article 24", "nations unies", "onu",
        "convention internationale", "convention relative",
    ],
    "salamanca": [
        "salamanque", "salamanca", "1994", "besoins educatifs",
        "besoins \u00e9ducatifs", "d\u00e9claration de salamanque",
    ],
    "algerie_loi_02_09": [
        "alg\u00e9rie", "algerie", "loi alg\u00e9rienne", "loi algerienne", "02-09",
    ],
    "tunisie_loi_2005_83": [
        "tunisie", "tunisienne", "loi tunisienne", "2005-83",
    ],
    "oms_definition_tsa": [
        "oms", "who", "d\u00e9finition", "definition", "cim-11", "cim11",
        "dsm", "vaccin", "cause", "origine", "diagnostic officiel",
    ],
}

_REG_GENERAL_KEYWORDS = [
    "loi", "l\u00e9gislation", "legislation", "r\u00e9glementation", "reglementation",
    "obligation", "droits", "texte de loi", "cadre l\u00e9gal", "cadre legal",
    "cadre juridique", "obligatoire", "\u0646\u0638\u0627\u0645", "\u0642\u0627\u0646\u0648\u0646",
    "\u062d\u0642\u0648\u0642", "\u0627\u062a\u0641\u0627\u0642\u064a\u0629",
]


def _detect_regulation_ids(message: str) -> list[str]:
    msg = message.lower()
    matched = []
    for reg_id, keywords in _REG_SPECIFIC_KEYWORDS.items():
        if any(kw in msg for kw in keywords):
            matched.append(reg_id)
    if matched:
        return matched
    if any(kw in msg for kw in _REG_GENERAL_KEYWORDS):
        return [t["id"] for t in _REGLEMENTATION.get("textes", [])]
    return []


def _format_regulation_response(reg_ids: list[str]) -> str:
    index = {t["id"]: t for t in _REGLEMENTATION.get("textes", [])}
    parts = []
    for rid in reg_ids:
        t = index.get(rid)
        if not t:
            continue
        part = f"### {t['titre']}\n\n*Source : {t['source']}*\n\n"
        if "algerie" in t:
            part += f"**{t['algerie']}**\n\n"
        if "tunisie" in t:
            part += f"**{t['tunisie']}**\n\n"
        part += t["texte"]
        parts.append(part)
    if not parts:
        return ""
    return "## Textes r\u00e9glementaires de r\u00e9f\u00e9rence\n\n" + "\n\n---\n\n".join(parts)


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------

_MIN_BM25_SCORE = 3.0  # Minimum score to consider a chunk relevant


class Agent(SimpleVectorlessMixin, SimpleRAGMixin, BaseRAGAgent):
    _AGENT_FILE = __file__

    def _retrieve_context(self, query: str, n_results: int = None, **kwargs) -> str:
        """Override with minimum score threshold to avoid spurious yellow banners."""
        from base.vectorless_mixin import _tokenize, _bm25_score
        chunks = getattr(self, '_instance_chunk_db', None) or []
        idf = getattr(self, '_instance_chunk_db_idf', None) or {}
        if not chunks or not idf:
            return ""
        if n_results is None:
            n_results = getattr(self, "retrieve_chunks", 5)
        query_tokens = _tokenize(query)
        if not query_tokens:
            return ""
        scored = []
        avg_kw = getattr(self, '_instance_chunk_db_avg_kw', 15.0)
        for chunk in chunks:
            score = _bm25_score(query_tokens, chunk.get("keywords", []), idf, avg_kw_len=avg_kw)
            if score >= _MIN_BM25_SCORE:
                scored.append((score, chunk))
        if not scored:
            return ""
        scored.sort(key=lambda x: -x[0])
        top = scored[:n_results]
        return "\n\n---\n\n".join(
            f"[Source: {c.get('source', 'unknown')}]\n{c.get('text', '')}"
            for _, c in top
        )

    async def chat_stream(self, user_message: str, history: list = None, **kwargs):
        # ── Level 1: Programmatic — regulatory texts (green) ─────────────────
        reg_ids = _detect_regulation_ids(user_message)
        if reg_ids:
            response = _format_regulation_response(reg_ids)
            if response:
                yield ("metadata", {"response_type": "programmatic", "category": "regulation"})
                yield ("procedural_banner", _banner_green())
                yield response
                return

        # ── Levels 2 & 3: Init, retrieve context, choose banner ──────────────
        if not self._chromadb_initialized:
            yield ("status", "Chargement du guide TSA...")
            self._init_chromadb()

        yield ("status", "R\u00e9flexion en cours...")
        context = self._retrieve_context(user_message)
        has_context = bool(context and context.strip())

        yield ("procedural_banner", _banner_yellow() if has_context else _banner_red())

        # ── LLM call ─────────────────────────────────────────────────────────
        model = kwargs.get("model_override") or self.model
        system = self._build_system_prompt()
        if context:
            system += f"\n\nContexte pertinent du guide pratique TSA :\n{context}"
        messages = [{"role": "system", "content": system}]
        if history:
            messages.extend(history)
        messages.append({"role": "user", "content": user_message})

        full_response = ""
        try:
            async for chunk in await self.client.chat.stream_async(model=model, messages=messages):
                content = chunk.data.choices[0].delta.content
                if content:
                    full_response += content
                    yield content
        except Exception as exc:
            if not full_response:
                yield f"\n\n*[Erreur: {type(exc).__name__}: {exc}]*"
                return
        self._query_history.append({"question": user_message, "response_length": len(full_response)})
