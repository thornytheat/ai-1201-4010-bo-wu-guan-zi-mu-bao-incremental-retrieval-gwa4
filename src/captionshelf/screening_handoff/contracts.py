from dataclasses import dataclass, field

from ..domain import InputError, integer, number, wording


class QuotaExceeded(InputError):
    """A screening asks for more devices than a licence currently allows."""


@dataclass(frozen=True)
class TrackNeed:
    language: str
    accessibility: tuple[str, ...]
    cut: str

    @property
    def identity(self):
        return self.language, self.accessibility, self.cut


@dataclass(frozen=True)
class ScreeningBrief:
    screening_id: str
    showtime: int
    needs: tuple[TrackNeed, ...]
    rehearsal_cut: str
    min_lead_seconds: int
    drift_limit_ms: int

    @classmethod
    def from_settings(cls, settings, now):
        showtime = integer(settings.get('showtime'), 'showtime', 1)
        if showtime <= now:
            raise InputError('showtime must remain in the future')
        raw_needs = settings.get('tracks', [])
        if not isinstance(raw_needs, list) or not raw_needs:
            raise InputError('a screening handoff requires at least one track need')
        needs = []
        for ordinal, item in enumerate(raw_needs, 1):
            if not isinstance(item, dict):
                raise InputError(f'track {ordinal}: expected object')
            needs.append(TrackNeed(wording(item.get('language', ''), 'track language', 24).casefold(),
                                   tuple(classified_sorted(item.get('accessibility', []))),
                                   wording(item.get('cut', ''), 'track cut', 80)))
        needs = tuple(needs)
        if not needs:
            raise InputError('a screening handoff requires at least one track need')
        return cls(wording(settings.get('screening_id', ''), 'screening id', 80), showtime, needs,
                   wording(settings.get('rehearsal_cut', ''), 'rehearsal cut', 80),
                   integer(settings.get('min_lead_seconds', 0), 'minimum lead seconds', 0, 100000),
                   integer(settings.get('max_drift_ms', 180), 'maximum drift ms', 0, 2000))


def classified_sorted(values):
    from ..domain import rows, string_set

    return sorted(string_set(rows(values, 'accessibility', 16), 'accessibility'))


@dataclass(frozen=True)
class ScreeningPolicy:
    rehearsal_lead_seconds: int
    retime_lead_seconds: int
    reliability_floor: float

    @classmethod
    def load(cls, frame):
        section = frame.data.get('config', {}).get('screening', {})
        if not isinstance(section, dict):
            raise InputError('invalid screening settings')
        return cls(integer(section.get('rehearsal_lead_seconds', 3600), 'rehearsal lead', 0, 100000),
                   integer(section.get('retime_lead_seconds', 1800), 'retime lead', 0, 100000),
                   number(section.get('reliability_floor', 0.0), 'screening reliability floor', 0, 1))


@dataclass(frozen=True)
class TrackDecision:
    need: TrackNeed
    record_key: str
    package_cut: str
    strategy: str
    drift_ms: int
    within_tolerance: bool
    reason: str = ''


@dataclass(frozen=True)
class HandoffPlan:
    status: str
    items: tuple[dict, ...]
    decisions: tuple[TrackDecision, ...]
    checks: tuple[str, ...]
    uncovered: tuple[dict, ...] = ()
    details: dict = field(default_factory=dict)

    @classmethod
    def blocked(cls, cause, decisions, uncovered, **details):
        return cls('manual-review', (), tuple(decisions), (cause,), tuple(uncovered), details)
