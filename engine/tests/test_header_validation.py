"""A malformed upstream header must not cost the whole response (#47)."""
from __future__ import annotations

import ssl

import httpx
import pytest
from fastapi.testclient import TestClient

from app.addons.replay import build_flow
from app.api.server import create_app
from app.proxy import ProxyEngine
from .test_http_protocol import origin
from .test_proxy import engine, free_port

# RFC 9113 forbids the trailing space; real servers send it and browsers accept it.
TRAILING_SPACE = (('set-cookie', 'sid=1; Path=/; '),)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['http2', 'http1.1'])
async def test_default_relays_response_with_whitespace_header_value(tmp_path, mode):
    async with origin(tmp_path, headers=TRAILING_SPACE) as (eng, url, received):
        record = await eng.replay.send(build_flow(url=url), http_mode=mode)
        assert record.error is None
        assert record.status_code == 200
        # mitmproxy trims the field value when it stores the header.
        assert dict(record.response_headers)['set-cookie'].rstrip() == 'sid=1; Path=/;'
        verify = ssl.create_default_context(cafile=str(tmp_path / 'mitm/mitmproxy-ca-cert.pem'))
        async with httpx.AsyncClient(proxy=f'http://127.0.0.1:{eng.settings.proxy_port}', verify=verify, http2=True) as browser:
            response = await browser.get(url)
        assert response.status_code == 200
        assert response.headers['set-cookie'].startswith('sid=1; Path=/;')
        assert len(received) == 2


@pytest.mark.asyncio
async def test_strict_mode_refuses_and_applies_without_restart(tmp_path):
    async with origin(tmp_path, headers=TRAILING_SPACE) as (eng, url, received):
        master = eng.master
        assert master.options.validate_inbound_headers is False
        assert await eng.set_strict_header_validation(True) == {'enabled': True}
        assert eng.master is master and master.options.validate_inbound_headers is True
        refused = await eng.replay.send(build_flow(url=url), http_mode='http2')
        assert 'surrounded by whitespace' in refused.error
        assert refused.status_code is None
        assert await eng.set_strict_header_validation(False) == {'enabled': False}
        assert eng.master is master
        relayed = await eng.replay.send(build_flow(url=url), http_mode='http2')
        assert relayed.error is None and relayed.status_code == 200


def test_rest_validates_persists_and_exports(tmp_path):
    eng = engine(tmp_path, free_port())
    eng.store.close()
    with TestClient(create_app(eng.settings), base_url='http://127.0.0.1') as client:
        running = client.app.state.engine
        assert client.get('/api/header-validation').json() == {'enabled': False}
        for bad in ({}, {'enabled': 1}, {'enabled': 'true'}):
            assert client.put('/api/header-validation', json=bad).status_code == 422
        assert client.put('/api/header-validation', json={'enabled': True}).json() == {'enabled': True}
        assert running.master.options.validate_inbound_headers is True
        exported = client.get('/api/project/export?include_flows=false').json()
        assert exported['settings'][ProxyEngine.HEADER_VALIDATION_SETTING] == '1'
        assert client.put('/api/header-validation', json={'enabled': False}).json() == {'enabled': False}
        assert running.master.options.validate_inbound_headers is False
        assert client.post('/api/project/import', json=exported).status_code == 200
        assert client.get('/api/header-validation').json() == {'enabled': True}
        assert running.master.options.validate_inbound_headers is True
