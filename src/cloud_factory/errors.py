"""The one error type for anything wrong with a spec."""


class SpecError(Exception):
    """A rejected spec. ``problems`` holds every problem, each as ``path: message``."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))
