"""Query phase, separate from ingestion:

question -> retriever (vector + keyword + exact-number search over stored chunks)
         -> answerer (Gemini, evidence only, structured JSON)
         -> verifier (Python checks citations, quoted values and calculations)
         -> pipeline (stores a QueryRecord and returns what was read back)
"""
