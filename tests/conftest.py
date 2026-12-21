import asyncio
import json
from unittest import mock

import pytest

from redmine_mcp.client import create_redmine
from redmine_mcp.config import Settings
from redmine_mcp.server import build_server

ALL_TOOLSETS = ('standard', 'expert_helpdesk', 'expert_agile', 'redmineup')


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.status_code = status_code
        self.history = []

        # bytes: a downloaded file
        if isinstance(payload, bytes):
            self.content = payload
        else:
            self.content = json.dumps(payload).encode() if payload is not None else b''

        self._payload = payload

    def json(self):
        return self._payload


class Server:
    """
    MCP server with the HTTP session replaced, responses are queued per test.
    """

    def __init__(self, read_only, monkeypatch):
        self.settings = Settings(
            url='https://redmine.test', api_key='secret', read_only=read_only, toolsets=ALL_TOOLSETS
        )
        self.redmine = create_redmine(self.settings)
        self.session = mock.Mock()
        self.redmine.engine.session = self.session
        # Downloads run in a temporary engine with a session of its own (Redmine.session)
        monkeypatch.setattr(type(self.redmine.engine), 'create_session', staticmethod(lambda **_: self.session))
        self.mcp, self.registered = build_server(self.settings, self.redmine)

    def respond(self, *payloads, status_code=200):
        self.session.request.side_effect = [FakeResponse(p, status_code) for p in payloads]

    def route(self, responses):
        """
        Answers by URL path, for tools that send requests in parallel. Unknown paths get a 404.
        """

        def answer(method, url, **kwargs):
            path = url.removeprefix(self.settings.url)
            return FakeResponse(responses[path]) if path in responses else FakeResponse(None, 404)

        self.session.request.side_effect = answer

    def call(self, name, /, **arguments):
        return json.loads(self.call_raw(name, **arguments).content[0].text)

    def call_raw(self, name, /, **arguments):
        return asyncio.run(self.mcp.call_tool(name, arguments))

    def tool_names(self):
        return {tool.name for tool in asyncio.run(self.mcp.list_tools())}

    @property
    def requests(self):
        return [(c.args[0], c.args[1], c.kwargs) for c in self.session.request.call_args_list]


@pytest.fixture
def ro(monkeypatch):
    return Server(read_only=True, monkeypatch=monkeypatch)


@pytest.fixture
def rw(monkeypatch):
    return Server(read_only=False, monkeypatch=monkeypatch)
