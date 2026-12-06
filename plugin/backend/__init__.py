"""Cornerman plugin backend modules."""

from backend.agent_manager import AgentManager
from backend.config_store import ConfigStore
from backend.daemon_manager import DaemonManager
from backend.http_client import DaemonHttpClient
from backend.native_manager import NativeOverlayManager
from backend.paths import PluginPaths
from backend.rex_bridge import RexBridge
from backend.voice_setup import VoiceSetupManager

__all__ = [
    "AgentManager",
    "ConfigStore",
    "DaemonHttpClient",
    "DaemonManager",
    "NativeOverlayManager",
    "PluginPaths",
    "RexBridge",
    "VoiceSetupManager",
]
