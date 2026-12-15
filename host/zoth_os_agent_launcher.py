#!/usr/bin/env python3
"""
zoth_os_agent_launcher.py — Zoth OS agent runtime shell
--------------------------------------------------------
Host-side agent launcher for the lattice bot. Provides:
  - CLI interface for listing and controlling agents
  - Agent lifecycle management (start/stop/status)
  - Agent parameter injection
  - Integration with zoth_agents.py for runtime agent definitions

Usage:
  python zoth_os_agent_launcher.py [--serial /dev/ttyACM0] list
  python zoth_os_agent_launcher.py [--serial /dev/ttyACM0] start <agent>
  python zoth_os_agent_launcher.py [--serial /dev/ttyACM0] stop <agent>
  python zoth_os_agent_launcher.py [--serial /dev/ttyACM0] status

Examples:
  python zoth_os_agent_launcher.py list
  python zoth_os_agent_launcher.py start zoth_agent
  python zoth_os_agent_launcher.py start --param "count=5" zoth_agent
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List

# Add the host directory to the path for agent imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

try:
    import serial
    HAS_PYSERIAL = True
except ImportError:
    HAS_PYSERIAL = False

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger('zoth_agent_launcher')

# =============================================================================//
# Constants
# =============================================================================//

DEFAULT_SERIAL_PORT = '/dev/ttyACM0'
BAUD_RATE = 115200

# ZothOS Protocol Commands
CMD_PING = 0x01
CMD_RENDER = 0x02
CMD_CLEAR = 0x03
CMD_SET_FIELD = 0x04
CMD_SET_RAMP = 0x05
CMD_SET_TUBE = 0x06
CMD_SET_PARAMS = 0x07
CMD_KEY_DOWN = 0x10
CMD_KEY_UP = 0x11
CMD_TOUCH = 0x12
CMD_AGENT_START = 0x20
CMD_AGENT_STOP = 0x21
CMD_AGENT_LIST = 0x22

# =============================================================================//
# Serial Protocol
# =============================================================================//

def encode_frame(cmd: int, payload: bytes = b'') -> bytes:
    """Encode a ZothLink frame with 0x7E start/end markers"""
    frame = bytes([0x7E])
    frame += bytes([cmd & 0xFF])
    frame += len(payload).to_bytes(2, 'little')
    frame += payload
    frame += bytes([0x7E])
    return frame

def send_command(ser: 'serial.Serial', cmd: int, payload: bytes = b'') -> bool:
    """Send a command to the ESP32 over serial"""
    if not HAS_PYSERIAL or not ser:
        return False
    try:
        frame = encode_frame(cmd, payload)
        ser.write(frame)
        ser.flush()
        logger.debug(f"Sent command {cmd:02X} ({len(payload)} bytes)")
        return True
    except Exception as e:
        logger.error(f"Serial send error: {e}")
        return False

def read_response(ser: 'serial.Serial', timeout: float = 1.0) -> Optional[bytes]:
    """Read a response frame from the ESP32"""
    if not HAS_PYSERIAL or not ser:
        return None
    start = time.time()
    while time.time() - start < timeout:
        if ser.in_waiting > 0:
            data = ser.read(ser.in_waiting)
            if 0x7E in data:
                return data
    return None

# =============================================================================//
# Agent Launcher
# =============================================================================//

class AgentLauncher:
    """Agent lifecycle manager for the lattice bot"""
    
    def __init__(self, serial_port: Optional[str] = None):
        self.serial = None
        self.port = serial_port or DEFAULT_SERIAL_PORT
        self._agents: List[Dict[str, Any]] = []
        self._running_agents: Dict[str, Dict[str, Any]] = {}
        
        if HAS_PYSERIAL and serial_port:
            try:
                self.serial = serial.Serial(serial_port, BAUD_RATE, timeout=1)
                logger.info(f"Connected to {serial_port}")
            except Exception as e:
                logger.error(f"Failed to open {serial_port}: {e}")
                self.serial = None
    
    def close(self):
        """Close the serial connection"""
        if self.serial and self.serial.is_open:
            self.serial.close()
            logger.info("Serial connection closed")
    
    def __enter__(self):
        return self
    
    def __exit__(self, *args):
        self.close()
    
    def _load_agents(self) -> List[Dict[str, Any]]:
        """Load agent definitions from zoth_agents.py"""
        agents_file = os.path.join(os.path.dirname(__file__), 'zoth_agents.py')
        
        if not os.path.exists(agents_file):
            # Return default agents if file doesn't exist
            return [
                {'id': 'zoth_agent', 'name': 'Zoth Agent', 'description': 'Main Zoth agent', 'type': 'general'},
                {'id': '1nc0gn30_agent', 'name': '1nc0gn30 Agent', 'description': 'GhostByte agent from 1nc0gn30.si', 'type': 'visual'},
                {'id': 'nous_agent', 'name': 'Nous Agent', 'description': 'NousResearch logo animation agent', 'type': 'visual'},
                {'id': 'zoth_os_agent', 'name': 'Zoth OS Agent', 'description': 'Zoth OS branding agent', 'type': 'system'}
            ]
        
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("zoth_agents", agents_file)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            
            agents = []
            
            # Look for agent classes
            for name in dir(module):
                obj = getattr(module, name)
                if hasattr(obj, 'agent_id'):
                    agents.append({
                        'id': obj.agent_id,
                        'name': getattr(obj, 'name', name.replace('_', ' ').title()),
                        'description': getattr(obj, 'description', ''),
                        'type': getattr(obj, 'agent_type', 'general')
                    })
            
            if not agents:
                agents = [
                    {'id': 'zoth_agent', 'name': 'Zoth Agent', 'description': 'Main Zoth agent', 'type': 'general'},
                    {'id': '1nc0gn30_agent', 'name': '1nc0gn30 Agent', 'description': 'GhostByte agent from 1nc0gn30.si', 'type': 'visual'},
                    {'id': 'nous_agent', 'name': 'Nous Agent', 'description': 'NousResearch logo animation agent', 'type': 'visual'},
                    {'id': 'zoth_os_agent', 'name': 'Zoth OS Agent', 'description': 'Zoth OS branding agent', 'type': 'system'}
                ]
            
            return agents
        except Exception as e:
            logger.error(f"Error loading agents: {e}")
            return [
                {'id': 'zoth_agent', 'name': 'Zoth Agent', 'description': 'Main Zoth agent', 'type': 'general'},
                {'id': '1nc0gn30_agent', 'name': '1nc0gn30 Agent', 'description': 'GhostByte agent from 1nc0gn30.si', 'type': 'visual'},
                {'id': 'nous_agent', 'name': 'Nous Agent', 'description': 'NousResearch logo animation agent', 'type': 'visual'},
                {'id': 'zoth_os_agent', 'name': 'Zoth OS Agent', 'description': 'Zoth OS branding agent', 'type': 'system'}
            ]
    
    def list_agents(self) -> List[Dict[str, Any]]:
        """List available agents"""
        self._agents = self._load_agents()
        return self._agents
    
    def start_agent(self, agent_id: str, params: Optional[Dict[str, Any]] = None) -> bool:
        """Start an agent"""
        if not self.serial:
            logger.error("No serial connection")
            return False
        
        # Send agent start command
        payload = json.dumps({
            'agent': agent_id,
            'params': params or {}
        }).encode()
        
        if send_command(self.serial, CMD_AGENT_START, payload):
            self._running_agents[agent_id] = {
                'id': agent_id,
                'params': params or {},
                'started_at': time.time()
            }
            logger.info(f"Started agent: {agent_id}")
            return True
        return False
    
    def stop_agent(self, agent_id: str) -> bool:
        """Stop an agent"""
        if not self.serial:
            logger.error("No serial connection")
            return False
        
        if send_command(self.serial, CMD_AGENT_STOP, agent_id.encode()):
            if agent_id in self._running_agents:
                del self._running_agents[agent_id]
            logger.info(f"Stopped agent: {agent_id}")
            return True
        return False
    
    def stop_all_agents(self) -> None:
        """Stop all running agents"""
        for agent_id in list(self._running_agents.keys()):
            self.stop_agent(agent_id)
    
    def get_running_agents(self) -> Dict[str, Dict[str, Any]]:
        """Get list of running agents"""
        return self._running_agents
    
    def send_key(self, key: str, pressed: bool = True) -> bool:
        """Send keyboard input to the ESP32"""
        if not self.serial:
            return False
        
        cmd = CMD_KEY_DOWN if pressed else CMD_KEY_UP
        payload = key.encode() if isinstance(key, str) else bytes([key])
        return send_command(self.serial, cmd, payload)
    
    def ping(self) -> bool:
        """Ping the ESP32"""
        if not self.serial:
            return False
        return send_command(self.serial, CMD_PING)
    
    def clear(self) -> bool:
        """Clear the display"""
        if not self.serial:
            return False
        return send_command(self.serial, CMD_CLEAR)
    
    def set_field(self, field_name: str) -> bool:
        """Set the current field"""
        if not self.serial:
            return False
        return send_command(self.serial, CMD_SET_FIELD, field_name.encode())
    
    def set_ramp(self, ramp_name: str) -> bool:
        """Set the glyph ramp"""
        if not self.serial:
            return False
        return send_command(self.serial, CMD_SET_RAMP, ramp_name.encode())
    
    def set_tube(self, tube_name: str) -> bool:
        """Set the color tube"""
        if not self.serial:
            return False
        return send_command(self.serial, CMD_SET_TUBE, tube_name.encode())

# =============================================================================//
# CLI
# =============================================================================//

def main():
    parser = argparse.ArgumentParser(
        description='Zoth OS Agent Launcher',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Examples:
  python zoth_os_agent_launcher.py list
  python zoth_os_agent_launcher.py start zoth_agent
  python zoth_os_agent_launcher.py start --param "count=5" zoth_agent
  python zoth_os_agent_launcher.py stop zoth_agent
  python zoth_os_agent_launcher.py status
'''
    )
    
    parser.add_argument('--serial', '-s', type=str, default=None,
                       help=f'Serial port (default: {DEFAULT_SERIAL_PORT})')
    parser.add_argument('--param', '-p', action='append',
                       help='Agent parameter (key=value)')
    
    subparsers = parser.add_subparsers(dest='command', help='Command')
    
    # List command
    subparsers.add_parser('list', help='List available agents')
    
    # Start command
    start_parser = subparsers.add_parser('start', help='Start an agent')
    start_parser.add_argument('agent', help='Agent ID to start')
    
    # Stop command
    stop_parser = subparsers.add_parser('stop', help='Stop an agent')
    stop_parser.add_argument('agent', help='Agent ID to stop')
    
    # Status command
    subparsers.add_parser('status', help='Show running agents status')
    
    # Clear command
    subparsers.add_parser('clear', help='Clear the display')
    
    # Ping command
    subparsers.add_parser('ping', help='Ping the ESP32')
    
    args = parser.parse_args()
    
    if not args.command:
        parser.print_help()
        return
    
    # Parse parameters
    params = {}
    if args.param:
        for p in args.param:
            if '=' in p:
                k, v = p.split('=', 1)
                params[k] = v
    
    with AgentLauncher(args.serial) as launcher:
        if args.command == 'list':
            agents = launcher.list_agents()
            print("\nAvailable Agents:")
            print("-" * 60)
            for agent in agents:
                print(f"  {agent['id']:20} {agent['name']}")
                print(f"    Description: {agent['description']}")
                print(f"    Type: {agent['type']}")
                print()
        
        elif args.command == 'start':
            if launcher.start_agent(args.agent, params):
                print(f"Started agent: {args.agent}")
            else:
                print(f"Failed to start agent: {args.agent}")
                sys.exit(1)
        
        elif args.command == 'stop':
            if launcher.stop_agent(args.agent):
                print(f"Stopped agent: {args.agent}")
            else:
                print(f"Failed to stop agent: {args.agent}")
                sys.exit(1)
        
        elif args.command == 'status':
            running = launcher.get_running_agents()
            if running:
                print("\nRunning Agents:")
                print("-" * 60)
                for agent_id, info in running.items():
                    print(f"  {agent_id} (started: {time.ctime(info['started_at'])})")
            else:
                print("No agents running")
        
        elif args.command == 'clear':
            if launcher.clear():
                print("Display cleared")
            else:
                print("Failed to clear display")
                sys.exit(1)
        
        elif args.command == 'ping':
            if launcher.ping():
                print("ESP32 pinged")
            else:
                print("Failed to ping ESP32")
                sys.exit(1)


if __name__ == '__main__':
    main()
