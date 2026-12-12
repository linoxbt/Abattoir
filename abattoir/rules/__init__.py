"""Invariant library, template generation and (Phase 3) LLM-proposed rules."""

from abattoir.rules.library import CHECKERS, RuleContext
from abattoir.rules.templates import generate as generate_template_rules

__all__ = ["CHECKERS", "RuleContext", "generate_template_rules"]
