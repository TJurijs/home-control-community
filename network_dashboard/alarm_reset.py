"""Reserved alarm identifiers for policy validation. This edition never dispatches resets."""
from datetime import datetime, timezone
import json
import re
import time
from urllib.parse import quote
from uuid import UUID

BASE='https://api.myuplink.com'
RESET_ACTION='myuplink.alarm_reset'
RESET_LIMITS={'min':0,'max':1,'max_delta':1,'cooldown_seconds':600,'daily_limit':3}


class ResetRefused(ValueError):
    pass


def identity(value, number):
    try:valid=isinstance(value,str) and len(value)==36 and str(UUID(value))==value.lower()
    except ValueError:valid=False
    if not valid:
        raise ResetRefused('Select a real alarm occurrence returned by the pump alarm API.')
    if type(number) is not int or not 1<=number<=2147483647:
        raise ResetRefused('Provide the expected numeric alarm code from that occurrence.')
    return value.lower(),number


def cached_selection(state, payload, now=None):
    ident,number=identity(payload.get('value'),payload.get('expected'))
    try:
        checked=datetime.fromisoformat(state['checked_at'].replace('Z','+00:00'))
        if checked.utcoffset() is None:raise ValueError()
        age=(time.time() if now is None else now)-checked.timestamp()
    except (KeyError,TypeError,ValueError):raise ResetRefused('Refresh pump alarms before requesting a reset.') from None
    items=state.get('items')
    if state.get('status')!='ok' or not -60<=age<=600 or not isinstance(items,list):
        raise ResetRefused('A recent, successful alarm read is required before requesting a reset.')
    matches=[a for a in items if isinstance(a,dict) and str(a.get('id','')).lower()==ident and str(a.get('alarmNumber'))==str(number)]
    if len(matches)!=1 or matches[0].get('status')!='Active':raise ResetRefused('The selected alarm is not currently reported active. No reset was requested.')
    return matches[0]


def reset_metadata(items, known=True):
    return {'reset_available':False, 'reset_mode':'disabled'}
