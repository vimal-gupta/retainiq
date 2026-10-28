"""Messaging channels behind one boundary, like llm_gateway does for the LLM.

Provider SDKs and HTTP formats stay in this package (provider.py defines the interface, whatsapp.py is the Meta WhatsApp Cloud API).
Business code (service.py) works with plain events and results, never with a provider's JSON. Credentials are encrypted at rest (crypto.py).
"""
