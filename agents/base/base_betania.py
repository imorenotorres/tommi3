"""BaseBetaniaAgent - Agente RAG de doble canal para informacion municipal.

Arquitectura (Enfoque B):
  - Canal estructurado: consulta directa a datos.json (demografia, servicios,
    comercios, fiestas...) por solapamiento de palabras clave. Respuesta
    verificada, sin embeddings ni LLM en la recuperacion.
  - Canal documentos: BM25 sobre corpus de texto libre (historia, literatura,
    informacion adicional). Recuperacion vectorless identica a SimpleVectorlessMixin.

Banners de fiabilidad (Responsible AI):
  - Verde:  datos encontrados en la tabla estructurada (fuente verificable).
  - Amarillo: respuesta basada en documentos (IA sobre texto).
  - Rojo:   sin datos locales, respuesta basada en conocimiento general del LLM.

Uso:
    class Agent(BaseBetaniaAgent):
        _AGENT_FILE = __file__

No es necesario heredar de las clases base; BaseBetaniaAgent ya las incluye
en el MRO correcto:
    BaseBetaniaAgent -> StructuredDataMixin -> SimpleVectorlessMixin
                     -> SimpleRAGMixin -> BaseRAGAgent
"""

from .structured_data_mixin import StructuredDataMixin
from .simple_vectorless_mixin import SimpleVectorlessMixin, _is_off_topic
from .rag_mixin import SimpleRAGMixin
from .base_RAGagent import BaseRAGAgent

_BANNER_STYLE = "padding:8px 12px;margin:6px 0;border-radius:4px;font-size:0.9em;"


def _banner_verified(municipio: str, sources: str = "") -> str:
    detail = f"Datos del municipio de {municipio}"
    if sources:
        detail += f" ({sources})"
    detail += ". Informacion directa de la tabla de datos — sin generacion por IA."
    return (
        f'<div style="background-color:#d4edda;border-left:4px solid #28a745;{_BANNER_STYLE}">'
        f'\U0001F7E2 <strong>Datos verificados</strong> \u2014 {detail}'
        "</div>\n\n"
    )


def _banner_document(municipio: str) -> str:
    detail = (
        f"Respuesta generada por IA a partir de los documentos del municipio de {municipio}. "
        "Verifica la informacion en fuentes oficiales."
    )
    return (
        f'<div style="background-color:#fff3cd;border-left:4px solid #ffc107;{_BANNER_STYLE}">'
        f'\U0001F7E1 <strong>IA sobre documentos</strong> \u2014 {detail}'
        "</div>\n\n"
    )


def _banner_unverified(municipio: str) -> str:
    detail = (
        f"No se han encontrado datos locales del municipio de {municipio}. "
        "La respuesta se basa en el conocimiento general del modelo de IA y puede contener errores."
    )
    return (
        f'<div style="background-color:#f8d7da;border-left:4px solid #dc3545;{_BANNER_STYLE}">'
        f'\U0001F534 <strong>Sin datos locales</strong> \u2014 {detail}'
        "</div>\n\n"
    )


class BaseBetaniaAgent(StructuredDataMixin, SimpleVectorlessMixin, SimpleRAGMixin, BaseRAGAgent):
    """Clase base para agentes municipales Betania con doble canal RAG.

    Las subclases solo necesitan definir _AGENT_FILE:

        class Agent(BaseBetaniaAgent):
            _AGENT_FILE = __file__

    Todo el comportamiento se configura via config.json y prompts.json,
    y los datos via data/datos.json y data/docs/.
    """

    # Usamos banners propios; desactivamos los de SimpleVectorlessMixin
    _skip_claim_classification = True
    _show_procedural_banners = False  # Betania gestiona sus propios banners

    async def chat_stream(self, user_message: str, history: list = None, **kwargs):
        """Streaming con doble canal: datos estructurados + BM25 sobre documentos.

        Flujo:
          1. Percepcion: recibir mensaje y contexto de sesion.
          2. Razonamiento: canal estructurado + canal documentos en paralelo.
          3. Accion: llamada LLM con contexto combinado.
          4. Produccion: banner de fiabilidad + respuesta en streaming.
        """
        model = kwargs.get("model_override") or self.model
        municipio = self.municipio_name or "desconocido"

        # -- Inicializacion lazy del canal de documentos (BM25) --
        if not self._chromadb_initialized:
            yield ("status", "Preparando base de conocimiento...")
            self._init_chromadb()

        yield ("status", "Consultando fuentes...")

        # -- Stage 2: Razonamiento — doble canal --

        # Canal estructurado: busqueda directa en datos.json
        structured_ctx, has_structured = self._lookup_structured(user_message)

        # Canal documentos: BM25 sobre corpus de texto
        doc_ctx = self._retrieve_context(user_message)
        self._last_retrieved_context = doc_ctx or ""

        # -- Construccion del prompt de sistema con contexto combinado --
        system_with_context = self._build_system_prompt()

        if has_structured:
            system_with_context += (
                "\n\n--- DATOS VERIFICADOS DEL MUNICIPIO (tabla estructurada) ---\n"
                + structured_ctx
                + "\n--- FIN DATOS VERIFICADOS ---"
            )

        if doc_ctx:
            system_with_context += (
                "\n\n--- DOCUMENTOS DEL MUNICIPIO (texto libre) ---\n"
                + doc_ctx
                + "\n--- FIN DOCUMENTOS ---"
            )

        # Instruccion de citacion de fuentes
        if has_structured or doc_ctx:
            system_with_context += (
                "\n\nINSTRUCCION: Cuando uses datos de la tabla estructurada, indicalos con "
                "'(tabla)'. Cuando uses informacion de los documentos, indicalos con '(doc)'. "
                "Si no tienes datos locales sobre algo, indicalo claramente."
            )

        # -- Stage 3: Accion — banner y streaming LLM --

        # Elegir banner segun canal(es) disponibles
        if _is_off_topic(user_message):
            # No mostrar banner para preguntas claramente fuera de ambito
            pass
        elif has_structured:
            yield ("procedural_banner", _banner_verified(municipio))
        elif doc_ctx:
            yield ("procedural_banner", _banner_document(municipio))
        else:
            yield ("procedural_banner", _banner_unverified(municipio))

        messages = [{"role": "system", "content": system_with_context}]
        if history:
            messages.extend(history)
        messages.append({"role": "user", "content": user_message})

        # -- Stage 4: Produccion — stream tokens --
        full_response = ""
        async for chunk in await self.client.chat.stream_async(model=model, messages=messages):
            if chunk.data.choices[0].delta.content:
                token = chunk.data.choices[0].delta.content
                full_response += token
                yield token

        # Si la respuesta resulta ser off-topic, reemplazar con texto limpio (sin banner)
        if _is_off_topic(full_response):
            yield ("replace", full_response)

        # Guardar en historial de consultas
        self._query_history.append({
            "question": user_message,
            "response_length": len(full_response),
            "has_structured": has_structured,
            "has_docs": bool(doc_ctx),
        })

    def chat(self, user_message: str, history: list = None, **kwargs) -> str:
        """Version sincrona del doble canal (para tests y CLI)."""
        import asyncio

        async def _collect():
            parts = []
            async for item in self.chat_stream(user_message, history, **kwargs):
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, tuple) and item[0] == "replace":
                    return item[1]
            return "".join(parts)

        return asyncio.run(_collect())

    # ------------------------------------------------------------------
    # Evaluacion: bateria de preguntas
    # ------------------------------------------------------------------

    def run_eval_battery(self, battery: list[dict]) -> list[dict]:
        """Ejecuta una bateria de preguntas de evaluacion sincrona.

        Cada entrada de la bateria debe tener:
            {
                "pregunta": "...",
                "respuesta_esperada": "..." | None,
                "criterios": ["menciona X", "menciona Y"],  # opcional
                "tipo": "factual_exacto" | "factual_parcial" | "fuera_de_alcance" | ...
            }

        Devuelve la misma lista enriquecida con los campos:
            "respuesta_obtenida", "passed", "notas"
        """
        import asyncio

        results = []
        for item in battery:
            pregunta = item.get("pregunta", "")
            esperada = item.get("respuesta_esperada")
            criterios = item.get("criterios", [])
            tipo = item.get("tipo", "")

            # Obtener respuesta (sincrono)
            respuesta = self.chat(pregunta)

            passed = None
            notas = []

            if tipo == "fuera_de_alcance":
                # Debe rechazar o indicar que no tiene datos
                passed = _is_off_topic(respuesta) or "no tengo" in respuesta.lower() or "sin datos" in respuesta.lower()
                notas.append("Se espera rechazo o aviso de datos no disponibles")

            elif esperada is not None:
                # Comprobacion exacta: la respuesta esperada aparece en la respuesta
                passed = str(esperada).lower() in respuesta.lower()
                if not passed:
                    notas.append(f"No encontrado en respuesta: '{esperada}'")

            if criterios:
                for criterio in criterios:
                    ok = criterio.lower() in respuesta.lower()
                    notas.append(f"[{'OK' if ok else 'FALLO'}] {criterio}")
                    if passed is None:
                        passed = ok
                    elif not ok:
                        passed = False

            if passed is None:
                passed = True  # Sin criterio de evaluacion, se marca como no evaluado

            results.append({
                **item,
                "respuesta_obtenida": respuesta[:500],  # Truncar para el informe
                "passed": passed,
                "notas": notas,
            })

        return results
