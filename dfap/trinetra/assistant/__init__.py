"""TRINETRA AI Investigation Assistant (program Module 14).

An evidence-grounded, case-scoped conversational assistant for the Investigation Command Centre: hybrid
retrieval over authorized case evidence (index), an intent-driven query engine over approved tools
(engine, tools), citation-checked answers that separate facts from hypotheses, conflicts and gaps, optional
model-assisted wording through the Module 04 gateway, conversations with retention (conversations), and AI
security controls (security). It is decision support only.
"""
from dfap.trinetra.assistant.service import ASSISTANT_ID, ASSISTANT_NAME, AssistantService

__all__ = ["AssistantService", "ASSISTANT_ID", "ASSISTANT_NAME"]
