from app.llm.prompts.p1_owner_v1_1 import P1_OWNER_PROMPT
from app.llm.prompts.p1_owner_v1_1 import PROMPT_VERSION as P1_PROMPT_VERSION
from app.llm.prompts.p2_classifier import P2_CLASSIFIER_PROMPT
from app.llm.prompts.p2_classifier import PROMPT_VERSION as P2_PROMPT_VERSION
from app.llm.prompts.p3_drafter import P3_DRAFTER_PROMPT
from app.llm.prompts.p3_drafter import PROMPT_VERSION as P3_PROMPT_VERSION
from app.llm.prompts.p4_campaign import P4_CAMPAIGN_PROMPT
from app.llm.prompts.p4_campaign import PROMPT_VERSION as P4_PROMPT_VERSION
from app.llm.prompts.p5_fallback import P5_FALLBACK_PROMPT
from app.llm.prompts.p5_fallback import PROMPT_VERSION as P5_PROMPT_VERSION

PROMPT_VERSIONS = {
    "P1": "p1_owner_v1_1",
    "P2": "p2_classifier",
    "P3": "p3_drafter",
    "P4": "p4_campaign",
    "P5": "p5_fallback",
}


def render(template: str, **kwargs: object) -> str:
    """Substitute {placeholder} tokens without touching JSON braces in the prompt."""
    out = template
    for key, value in kwargs.items():
        out = out.replace("{" + key + "}", str(value))
    return out


__all__ = [
    "P1_OWNER_PROMPT",
    "P2_CLASSIFIER_PROMPT",
    "P3_DRAFTER_PROMPT",
    "P4_CAMPAIGN_PROMPT",
    "P5_FALLBACK_PROMPT",
    "P1_PROMPT_VERSION",
    "P2_PROMPT_VERSION",
    "P3_PROMPT_VERSION",
    "P4_PROMPT_VERSION",
    "P5_PROMPT_VERSION",
    "PROMPT_VERSIONS",
    "render",
]
