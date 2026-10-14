"""Audit-trail checks shared by the scenario agents.

Traceability is asserted per action, against entries produced by the
current run. Two rules follow from defects found while testing:

* Counting entries is not coverage. Two records of list_deployments do
  not show that get_audit_log was also traced.
* Entries left by an earlier run must not count. The scenarios compare a
  snapshot taken before the agent acts with one taken after, so only
  what this run produced is considered.

Reading the audit trail is excluded from the actions whose traceability
is asserted. It is the instrument the demo uses to display the trail,
not an infrastructure action under test, and in the REST Target API the
endpoint is deliberately open and unaudited so it can be read without a
token. Excluding it keeps both agents asserting the same contract.
"""


def entries_added(before, after):
    """Entries appended while the agent was acting.

    The trail is append-only, so anything beyond the original length
    belongs to this run. A shorter list means the service restarted, in
    which case everything present is new.
    """
    if len(after) >= len(before):
        return after[len(before):]
    return after


def coverage(entries, client_id, expected_actions):
    """Split expected_actions into (covered, missing).

    An action counts as covered only when an entry attributes it to this
    client, so duplicates of one action cannot stand in for another.
    """
    expected = set(expected_actions)
    present = {e.get("action") for e in entries
               if e.get("client_id") == client_id}
    return expected & present, expected - present
