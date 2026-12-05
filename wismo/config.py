"""Settings, file paths and the business rules loaded from config/rules.yaml."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = ROOT / "config" / "rules.yaml"
DATA_PATH = ROOT / "data" / "shipments.json"


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env loader so the project needs no extra dependency. Real env vars win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip().strip('"'))


load_dotenv()

MODEL = os.getenv("WISMO_MODEL", "claude-opus-5-5")
EFFORT = os.getenv("WISMO_EFFORT", "medium")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
MAX_AGENT_TURNS = int(os.getenv("WISMO_MAX_TURNS", "8"))
# How the LLM agent works (see README "Architecture"):
#   casefile - code gathers and diagnoses first; the agent reads that case file, decides what to do and
#              writes the replies. Looks things up itself only when the case file cannot answer. (default)
#   explore  - the agent gathers everything itself with tools, step by step (kept for comparison).
AGENT_MODE = os.getenv("WISMO_AGENT_MODE", "casefile")


def llm_provider() -> str | None:
    """Which LLM drives the agent: WISMO_PROVIDER if set, else whichever key is present, else None (rules)."""
    choice = os.getenv("WISMO_PROVIDER", "").lower()
    if choice in ("gemini", "claude"):
        return choice
    if choice == "rules":
        return None
    if os.getenv("GEMINI_API_KEY"):
        return "gemini"
    if os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"):
        return "claude"
    return None


@dataclass(frozen=True)
class Rules:
    """Typed access to rules.yaml."""

    raw: dict

    @classmethod
    def load(cls, path: Path = RULES_PATH) -> Rules:
        return cls(yaml.safe_load(path.read_text()))

    @cached_property
    def partners(self) -> dict[str, dict]:
        return self.raw["partners"]

    def step(self, milestone: str) -> dict:
        return self.raw["steps"].get(milestone) or self.raw["exceptions"].get(milestone, {})

    def exception(self, milestone: str) -> dict | None:
        return self.raw["exceptions"].get(milestone)

    def label(self, milestone: str) -> str:
        return self.step(milestone).get("label", milestone)

    def partner_label(self, partner: str) -> str:
        return self.partners[partner]["label"]

    def partner_ask(self, flag: str) -> str:
        return self.raw["partner_asks"].get(flag, "")

    @property
    def routing(self) -> dict:
        return self.raw["routing"]

    def sensitive_words_in(self, text: str) -> list[str]:
        """Words in a customer message that always need a human (refund, damaged, legal, ...)."""
        # "Is it lost?" is worry the agent can answer from the evidence; "my parcel is lost" is a claim.
        # Words listed under worry_words count only outside a question.
        worry = set(self.routing.get("worry_words", []))
        statements = " ".join(part for part in re.split(r"(?<=[.!?\n])", text.lower()) if not part.strip().endswith("?"))
        words, stated = set(re.findall(r"[a-z]+", text.lower())), set(re.findall(r"[a-z]+", statements))
        return [w for w in self.routing["sensitive_words"] if w in (stated if w in worry else words)]
