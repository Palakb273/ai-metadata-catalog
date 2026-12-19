import os
import sys

# Tests must never reach real services: no Mongo, no Groq.
os.environ["MONGODB_URI"] = ""
os.environ.setdefault("GROQ_API_KEY", "test-key-not-used")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("ROUTING", "escalate")  # pipeline tests exercise routing; one test covers "off"
