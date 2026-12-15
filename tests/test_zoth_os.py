#!/usr/bin/env python3
"""
test_zoth_os.py — Zoth OS integration tests
-------------------------------------------
Tests the Zoth OS web interface, agent launcher, and firmware brand glyphs.
"""

import os
import sys

# Add host directory to path (repo_root/host)
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
HOST_DIR = os.path.join(REPO_ROOT, 'host')
if HOST_DIR not in sys.path:
    sys.path.insert(0, HOST_DIR)


def test_zoth_os_server():
    """Test Zoth OS server imports and generates valid dashboard HTML."""
    from zoth_os_server import ZothOSHandler, CMD_PING, CMD_RENDER, CMD_CLEAR

    assert CMD_PING == 0x01
    assert CMD_RENDER == 0x02
    assert CMD_CLEAR == 0x03

    handler = ZothOSHandler.__new__(ZothOSHandler)
    ui = handler._get_ui()

    assert '<!DOCTYPE html>' in ui, "UI should be valid HTML"
    assert 'ZOTH OS' in ui, "UI should contain ZOTH OS branding"
    assert '1nc0gn30' in ui, "UI should contain 1nc0gn30 branding"
    assert 'nousresearch' in ui.lower() or 'nous' in ui.lower(), "UI should contain NousResearch branding"
    assert 'Host Wardrive' in ui, "UI should include Host Wardrive & Audit Report panel"
    assert '/api/wardrive/status' in ui, "UI should wire /api/wardrive/status"
    assert '/api/wardrive/audit' in ui, "UI should wire /api/wardrive/audit"


def test_agent_launcher():
    """Test agent launcher imports and discovers expected agents."""
    from zoth_os_agent_launcher import (
        AgentLauncher,
        CMD_AGENT_START,
        CMD_AGENT_STOP,
        CMD_AGENT_LIST,
    )

    assert CMD_AGENT_START == 0x20
    assert CMD_AGENT_STOP == 0x21
    assert CMD_AGENT_LIST == 0x22

    launcher = AgentLauncher()
    agents = launcher.list_agents()
    assert len(agents) >= 4, "Should find expected built-in agents"

    agent_ids = [a['id'] for a in agents]
    assert 'zoth_agent' in agent_ids, "Should find zoth_agent"
    assert '1nc0gn30_agent' in agent_ids, "Should find 1nc0gn30_agent"
    assert 'nous_agent' in agent_ids, "Should find nous_agent"
    assert 'zoth_os_agent' in agent_ids, "Should find zoth_os_agent"


def test_lattice_core_brands():
    """Test LatticeCore.h has the required brand glyphs when present."""
    core_file = os.path.join(
        REPO_ROOT, 'firmware', 'zoth_lattice_bot', 'LatticeCore.h'
    )
    if not os.path.exists(core_file):
        return

    with open(core_file, 'r', encoding='utf-8') as f:
        content = f.read()

    assert 'RAMP_1NC0GN30' in content, "1nc0gn30 ramp should be defined"
    assert 'RAMP_NOUS' in content, "nousresearch ramp should be defined"
    assert 'brandZoth' in content and '"zoth"' in content, "zoth field should be defined"


if __name__ == '__main__':
    test_lattice_core_brands()
    test_zoth_os_server()
    test_agent_launcher()
    print("✓ All tests passed!")
