"""Development mode: contracts, model selection, usage, workspaces and runs. See docs/DEVMODE.md."""


class DevError(Exception):
    """A refusal the caller can act on."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
