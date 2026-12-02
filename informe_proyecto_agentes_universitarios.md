# Informe de Proyecto: Entorno de Agentes de IA para Docentes Universitarios
**Duración:** 6 meses | **Base tecnológica:** tommi3 + UltiR

---

## 1. Contexto y punto de partida

El proyecto parte de una infraestructura ya funcional: **tommi3**, un servidor de agentes de IA construido en Python que implementa una arquitectura modular basada en clases base (`BaseRAGAgent`, `SimpleVectorlessMixin`, `VectorlessMixin`), un servidor web Flask (`web/app.py`) y un frontend para interacción con los agentes. Sobre esta base existe ya un agente operativo de tipo tutor — **Eulalia** — que combina RAG sobre documentos de asignatura con capacidades de tutorización activa, autenticación SSO (Moodle), gestión de usuarios y seguimiento del progreso.

Complementa esta infraestructura **UltiR**, una plataforma web de herramientas LTI que ya incorpora un diseñador de tutores socráticos, con variante para uso local. Este conjunto constituye una base sólida y probada sobre la cual construir el entorno universitario propuesto.

El objetivo del proyecto es generalizar esta base para que **cualquier docente**, sin conocimientos técnicos avanzados, pueda crear, configurar y desplegar sus propios agentes de IA — de tipo RAG o Socrático — integrados en su entorno institucional.

---

## 2. Fases del proyecto

---

### FASE 1 — Diseño básico de agentes de referencia
**Duración estimada: 1 mes**

#### Objetivo
Crear un agente prototipo de cada tipo que sirva como referencia técnica y pedagógica, y que permita identificar y documentar el espacio de parámetros que los define.

#### Agente tipo RAG
Un agente RAG permite al docente cargar documentación de su asignatura (apuntes, artículos, guías) y ofrece a los estudiantes respuestas fundamentadas en ese material, con indicación de fiabilidad. La base ya existe en tommi3 (`SimpleVectorlessMixin`, `base_RAGagent.py`).

Parámetros clave a identificar y documentar:
- Fuentes de conocimiento: formato, volumen, actualización
- Estrategia de recuperación (chunking, umbral de similitud, número de fragmentos)
- Prompt de sistema: tono, restricciones temáticas, idioma
- Indicadores de fiabilidad de respuesta (ya implementado en Eulalia: semáforo verde/amarillo/rojo)
- Límites de respuesta (longitud, citación obligatoria, rechazo de off-topic)

#### Agente tipo Socrático
Un agente socrático no da respuestas directas sino que guía al estudiante mediante preguntas, detecta errores conceptuales y adapta su estrategia. El diseñador de UltiR ya genera este tipo de agentes.

Parámetros clave:
- Objetivos de aprendizaje declarados
- Nivel de ayuda permitido (andamiaje)
- Estrategia ante errores repetidos
- Criterios de cierre de sesión (aprendizaje alcanzado)
- Idioma y registro

#### Entregable
Dos agentes funcionales y desplegados, con documentación técnica de sus parámetros, y una **ficha de diseño** por tipo de agente utilizable en fases posteriores.

---

### FASE 2 — Optimización y control de uso
**Duración estimada: meses 2–5 (iterable)**

#### Objetivo
Establecer mecanismos de control que garanticen un uso responsable, seguro y eficiente de los agentes, sin comprometer la experiencia del usuario.

#### Control de consumo
- **Límites por usuario**: cuota diaria/semanal de tokens o consultas, configurable por agente y por rol (estudiante / docente / invitado)
- **Límites por sesión**: longitud máxima de conversación, número de turnos
- **Gestión de contexto**: estrategias de truncado y resumen de historial para reducir tokens sin perder coherencia
- **Caché de respuestas**: almacenamiento de respuestas a consultas frecuentes para evitar llamadas redundantes a la API

#### Seguridad y prevención de mal uso
- Filtros de contenido en entrada y salida
- Detección de intentos de jailbreak o extracción de prompt de sistema
- Rate limiting por IP y por usuario autenticado (ya parcialmente implementado en tommi3)
- Registro de interacciones con anonimización configurable (ya implementado en algoria_map)

#### Analítica de uso
Integración con herramientas de monitorización:
- **Dashboard interno**: métricas de uso por agente (tokens consumidos, consultas, usuarios únicos, tasa de rechazo), exportables para informes
- **API de Mistral**: aprovechamiento de los logs y métricas que el propio proveedor ofrece sobre consumo

#### Configurabilidad
Dado que algunos parámetros óptimos solo se conocen con uso real, se diseñará un panel de configuración por agente que permita ajustar en caliente: cuotas, límites, umbrales de fiabilidad y estrategias de caché, sin necesidad de redespliegue.

#### Entregable
Sistema de control de uso operativo, panel de configuración, integración con Matomo, y documento de recomendaciones basado en primeros datos de uso.

---

### FASE 3 — Generador de agentes
**Duración estimada: meses 2–5 (iterable)**

#### Objetivo
Desarrollar una herramienta intuitiva y multilingüe que permita a cualquier docente diseñar y desplegar su propio agente sin intervención técnica.

#### Punto de partida
Ya existe en UltiR un diseñador de tutores socráticos (sección *Repository → Available Tools → Design*) con variante local. Este diseñador se tomará como referencia y se ampliará para cubrir también agentes RAG.

#### Funcionalidades del generador
- **Interfaz guiada paso a paso**: el docente responde preguntas sobre su asignatura, objetivos, estilo pedagógico y restricciones; el sistema genera automáticamente el prompt de sistema y la configuración del agente
- **Multilingüe**: interfaz disponible al menos en español, inglés y portugués; los agentes generados pueden configurarse en cualquier idioma
- **Carga de documentos**: para agentes RAG, interfaz de subida de archivos (PDF, DOCX, MD) con procesamiento automático
- **Vista previa y prueba**: el docente puede probar el agente antes de desplegarlo, con un entorno de sandbox
- **Exportación**: el agente generado puede descargarse para uso local o desplegarse directamente en el servidor institucional
- **Versionado**: historial de versiones del agente, posibilidad de revertir cambios

#### Integración con tommi3
El generador producirá agentes compatibles con la arquitectura de tommi3, aprovechando las clases base existentes. Un agente nuevo se creará como una instancia configurada de `BaseRAGAgent` o del módulo socrático, sin necesidad de escribir código.

#### Entregable
Generador de agentes funcional, integrado en UltiR, probado con al menos tres docentes piloto de diferentes áreas.

---

### FASE 4 — Análisis final de coste y escalabilidad
**Duración estimada: meses 5-6**

#### Objetivo
Obtener una estimación fundamentada del coste computacional y en tokens del uso intensivo de los agentes, basada en datos reales del piloto o en simulaciones. (Nota: está previsto realizar un curso intensivo sobre creación de agentes en mayo de 2027. En dicho curso los estudiantes (docentes en sus respectivas asignaturas) deberán crear un tutor socrático y, posiblemente, un tutor RAG. Estos agentes podrían servir de base para esta fase del proyecto.)

#### Metodología
- **Datos reales**: Se analizarán los registros internos de tommi3 y Mistral
- **Simulación**: en caso de datos insuficientes, se generarán perfiles de uso ficticios pero realistas (número de usuarios, distribución horaria, longitud media de consultas) y se ejecutarán baterías de pruebas automatizadas
- **Escenarios analizados**:
  - Uso medio (100–500 usuarios activos)
  - Uso intensivo (1.000+ usuarios, período de exámenes)
  - Uso mixto (varios agentes simultáneos de distinto tipo)

#### Métricas analizadas
- Tokens consumidos por sesión, por usuario y por agente
- Coste económico estimado por escenario (API vs hardware propio)
- Latencia media y en pico
- Efecto de las optimizaciones de Fase 2 sobre el consumo
- Proyección de coste a 1 y 3 años según crecimiento esperado

#### Entregable
Informe técnico-económico con recomendaciones sobre modelo de despliegue (API, hardware propio o híbrido) y configuración óptima para el volumen de uso esperado por la universidad.

---

## 3. Planificación temporal

| Mes | Actividades principales |
|---|---|
| 1 | Análisis de la base existente; diseño de los agentes RAG y socrático prototipos |
| 2 | Inicio de Fase 2 (control de uso básico) |
| 3 | Optimización y seguridad; inicio del generador de agentes (Fase 3) |
| 4 | Panel de configuración; avance del generador |
| 5 | Piloto con docentes; iteración Fases 2–3; inicio del análisis de costes |
| 6 | Análisis final; documentación; informe de resultados y recomendaciones |

> Las fases 2, 3 y 4 son iterables: los datos obtenidos en cada ciclo informan mejoras en las anteriores.

---

## 4. Recursos y tecnología

| Componente | Tecnología |
|---|---|
| Backend agentes | Python, Flask, tommi3 (existente) |
| Frontend | HTML/JS, UltiR (existente) |
| Modelos LLM | Mistral API (principal) |
| Analítica | Dashboard interno |
| Autenticación | Moodle SSO / LTI (ya implementado en Eulalia y UltiR) |
| Almacenamiento | Ficheros planos TSV/JSON para configuraciones; índice vectorial ligero para RAG |
| Despliegue | Servidor Linux existente (gloria.uma.es o equivalente) |

---

## 5. Riesgos y mitigaciones

| Riesgo | Mitigación |
|---|---|
| Uso excesivo de tokens en piloto | Cuotas configurables desde el inicio (Fase 2 anticipada) |
| Resistencia de docentes a la herramienta | Generador multilingüe e intuitivo; sesiones de formación breves |
| Cambios en la API de Mistral (precios, disponibilidad) | Arquitectura desacoplada; posibilidad de cambiar proveedor sin reescribir agentes |
| Datos sensibles de estudiantes | Matomo autoalojado; logs anonimizados; cumplimiento GDPR |
| Calidad irregular de agentes generados | Sandbox de prueba obligatorio antes del despliegue |

---

## 6. Resultado esperado

Al finalizar el proyecto, la universidad dispondrá de:

1. **Dos agentes de referencia** (RAG y Socrático) documentados y desplegados
2. **Sistema de control de uso** con analítica, cuotas y seguridad configurables
3. **Generador de agentes** integrado en UltiR, accesible a cualquier docente sin conocimientos técnicos
4. **Informe de coste y escalabilidad** que permita tomar decisiones informadas sobre la expansión del servicio

La arquitectura resultante será modular, multilingüe, integrable con Moodle vía LTI, y dimensionable para crecer desde un piloto pequeño hasta un despliegue institucional a gran escala.
