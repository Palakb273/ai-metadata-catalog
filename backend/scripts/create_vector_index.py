"""
One-time setup: create the Atlas Vector Search index used by RAG chat.

    cd backend && python scripts/create_vector_index.py

Needs MONGODB_URI pointing at an Atlas cluster (M0 free tier works).
Then set ATLAS_VECTOR_SEARCH=true for the API.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pymongo.operations import SearchIndexModel

from mongo_client import get_collection
from rag import VECTOR_INDEX_DEFINITION, VECTOR_INDEX_NAME

col = get_collection("column_vectors")
if col is None:
    sys.exit("MONGODB_URI is not set")

existing = {i["name"] for i in col.list_search_indexes()}
if VECTOR_INDEX_NAME in existing:
    print(f"Index '{VECTOR_INDEX_NAME}' already exists.")
else:
    col.create_search_index(SearchIndexModel(
        definition=VECTOR_INDEX_DEFINITION, name=VECTOR_INDEX_NAME, type="vectorSearch"))
    print(f"Created '{VECTOR_INDEX_NAME}'. Atlas builds it in about a minute.")
