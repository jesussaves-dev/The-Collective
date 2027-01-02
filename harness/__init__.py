"""Standalone runtime. Keep network and agent imports off the monitor path."""

from importlib import import_module

__version__ = "1.0.0-beta.1"

_EXPORTS = {
    'agent': ('AgentError', 'build_messages', 'messages_from_events', 'run_agent'),
    'provider': ('DEFAULT_BASE_URL', 'Provider', 'OpenAICompatibleProvider',
                 'ProviderConfigError', 'ProviderError', 'ProviderResponse',
                 'ToolCall', 'load_config'),
    'sessions': ('SessionStore',),
    'tools': ('ToolRegistry',),
}
__all__ = [name for names in _EXPORTS.values() for name in names]


def __getattr__(name):
    for module, names in _EXPORTS.items():
        if name in names:
            value = getattr(import_module(f'.{module}', __name__), name)
            globals()[name] = value
            return value
    raise AttributeError(name)
