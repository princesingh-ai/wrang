from app.llm.prompts.p1_owner import P1
from app.llm.prompts.p2_classifier import P2
from app.llm.prompts.p3_drafter import P3
from app.llm.prompts.p4_campaign import P4
from app.llm.prompts.p5_fallback import P5

PROMPT_VERSIONS = {
    "P1": "p1_owner",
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


__all__ = ["P1", "P2", "P3", "P4", "P5", "PROMPT_VERSIONS", "render"]
