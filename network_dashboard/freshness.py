"""Collection freshness is distinct from a device value's last-change time."""
from datetime import datetime, timezone


def annotate(node, maximum_age, now=None):
    now = now or datetime.now(timezone.utc)
    try:
        checked = datetime.fromisoformat(node.get('checked_at') or '')
        age = (now - checked).total_seconds()
        fresh = 0 <= age <= maximum_age
    except (ValueError, TypeError):
        age, fresh = None, False
    node['freshness'] = {'fresh': fresh, 'age_seconds': age, 'maximum_age_seconds': maximum_age}
    if not fresh:
        node['observed_online'] = node.get('online')
        node['online'] = None
        node['status'] = 'unknown'
    return node
