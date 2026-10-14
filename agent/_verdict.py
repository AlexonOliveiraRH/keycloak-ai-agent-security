"""Shared run verdict for the demo scenarios.

Exit codes carry meaning so a CI job can tell the three cases apart:

  0  the expected result was actually demonstrated
  1  a run contradicted the security claim (treat as a finding)
  2  the run was inconclusive - nothing was demonstrated either way,
     usually because Keycloak, Ollama or a service was unavailable

Exit 0 must never mean "no contradiction was detected". An unreachable
service produces no contradiction, and that is not a passing lab.
"""

EXIT_DEMONSTRATED = 0
EXIT_CONTRADICTED = 1
EXIT_INCONCLUSIVE = 2


class RunVerdict:
    """Collects the outcome of every scenario in one process."""

    def __init__(self):
        self.demonstrated = 0
        self.inconclusive = 0
        self.contradicted = False

    def demonstrate(self):
        """The scenario proved what it set out to prove."""
        self.demonstrated += 1

    def contradict(self):
        """The scenario observed the opposite of the security claim."""
        self.contradicted = True

    def inconclude(self):
        """The scenario could not reach a conclusion."""
        self.inconclusive += 1

    @property
    def exit_code(self):
        if self.contradicted:
            return EXIT_CONTRADICTED
        if self.inconclusive or not self.demonstrated:
            return EXIT_INCONCLUSIVE
        return EXIT_DEMONSTRATED
