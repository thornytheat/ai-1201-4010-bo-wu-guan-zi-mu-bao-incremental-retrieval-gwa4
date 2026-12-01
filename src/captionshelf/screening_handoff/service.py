from ..domain import InputError
from .contracts import HandoffPlan
from .planning import plan_tracks


def is_screening_brief(settings):
    return bool(settings.get('showtime') and settings.get('tracks'))


def build(query, selection, frame):
    plan = plan_tracks(query, selection, frame)
    if type(plan) is not HandoffPlan:
        raise InputError('issue a structured screening handoff')
    return plan
