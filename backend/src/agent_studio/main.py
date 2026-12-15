"""ASGI entry point for the local Agent Studio backend."""

from agent_studio.api import create_app

app = create_app()
