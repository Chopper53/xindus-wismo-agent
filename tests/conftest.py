"""Tests never call paid services: no Langfuse traces, no Jev router (the .env keys are for real runs)."""

import os

os.environ["LANGFUSE_PUBLIC_KEY"] = ""
os.environ["LANGFUSE_SECRET_KEY"] = ""
os.environ["OPENROUTER_API_KEY"] = ""
os.environ["WISMO_DEBOUNCE"] = "0.05"  # chat turns wait this long for more messages
