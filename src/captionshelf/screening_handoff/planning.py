from ..domain import integer, number, wording
from ..sync_order.ordering import corroboration
from .contracts import HandoffPlan, ScreeningBrief, ScreeningPolicy, TrackDecision


def _language_fit(package, wanted):
    actual = package.get('language', '')
    if not isinstance(actual, str):
        return 0
    if not wanted or actual == wanted:
        return 1.0
    if actual and actual.partition('-')[0] == wanted.partition('-')[0]:
        return 0.8
    return 0


def _supports_accessibility(package, need):
    offered = package.get('accessibility', [])
    return set(need.accessibility) <= set(offered if isinstance(offered, (list, tuple)) else [])


def _drift(package):
    return integer(package.get('drift_ms', 0), 'subtitle offset', -100000, 100000)


def _cut(package):
    return wording(package.get('cut', ''), 'editorial cut', 80)


def evaluate_candidate(hit, need, brief, policy, now):
    record = hit.record
    package = record.subtitle_parameters
    language_fit = _language_fit(package, need.language)
    if language_fit == 0 or not _supports_accessibility(package, need):
        return None
    drift = _drift(package)
    within_tolerance = abs(drift) <= brief.drift_limit_ms
    package_cut = _cut(package)
    # A package without an explicit cut is treated as authored for the planned
    # (native) version. Only a package explicitly declaring a different cut is a
    # borrowed cross-cut pairing that needs a rehearsal or a retime.
    same_cut = not package_cut or package_cut == need.cut
    if same_cut:
        if not within_tolerance:
            return TrackDecision(need, record.key, package_cut, 'rejected', drift, False,
                                 'same-cut-drift-outside-tolerance')
        return TrackDecision(need, record.key, package_cut, 'native-cut', drift, True)

    # A package authored for another editorial cut can only be paired after
    # retiming; pairs whose timing error exceeds the screening floor never issue.
    if not within_tolerance:
        return TrackDecision(need, record.key, package_cut, 'rejected', drift, False,
                             'cross-cut-drift-outside-tolerance')
    lead = brief.showtime - now
    retime_lead = integer(package.get('retime_lead_seconds', policy.retime_lead_seconds),
                          'retime lead seconds', 0, 100000)
    rehearsal_possible = lead >= policy.rehearsal_lead_seconds
    retime_possible = lead >= max(retime_lead, brief.min_lead_seconds)
    if rehearsal_possible:
        # Switching the screening version requires another full rehearsal.
        return TrackDecision(need, record.key, package_cut, 'switch-version-rehearse', drift, True,
                             'time-allows-version-switch')
    if retime_possible:
        # Keep the planned version and retime the borrowed track in place.
        return TrackDecision(need, record.key, package_cut, 'keep-version-retime', drift, True,
                             'retime-borrowed-subtitles')
    return TrackDecision(need, record.key, package_cut, 'rejected', drift, False,
                         'insufficient-lead-for-rehearsal-or-retime')


def _reliability(hit, query):
    probability, _, _ = corroboration(hit.record, query)
    return probability


def plan_tracks(query, selection, frame):
    brief = ScreeningBrief.from_settings(query.playback_settings, query.at)
    policy = ScreeningPolicy.load(frame)
    decisions = []
    chosen = []
    uncovered = []
    for need in brief.needs:
        best = None
        rejections = []
        for hit in selection.playback_packages:
            decision = evaluate_candidate(hit, need, brief, policy, query.at)
            if decision is None:
                continue
            if decision.strategy == 'rejected':
                rejections.append(decision)
                continue
            probability = _reliability(hit, query)
            if probability < policy.reliability_floor:
                rejections.append(TrackDecision(need, hit.record.key, decision.package_cut, 'rejected',
                                                decision.drift_ms, False, 'below-screening-reliability-floor'))
                continue
            rank = (probability, hit.score)
            if best is None or rank > best[0]:
                best = (rank, hit, decision)
        decisions.extend(rejections)
        if best is None:
            uncovered.append({'language': need.language, 'accessibility': list(need.accessibility),
                              'cut': need.cut})
            continue
        _, hit, decision = best
        decisions.append(decision)
        chosen.append((hit, decision, need))
    if uncovered:
        return HandoffPlan.blocked('screening-track-coverage-incomplete', decisions, uncovered,
                                   required_languages=sorted({need.language for need in brief.needs}),
                                   required_accessibility=sorted({flag for need in brief.needs
                                                                  for flag in need.accessibility}))
    return _assemble(query, brief, chosen, decisions, frame)


def _assemble(query, brief, chosen, decisions, frame):
    items = []
    quota_demand = {}
    for hit, decision, need in chosen:
        record = hit.record
        package = record.subtitle_parameters
        licence = wording(package.get('license_ref', ''), 'license ref', 120)
        asset = wording(package.get('asset_ref', ''), 'asset ref', 120)
        if not licence or not asset:
            return HandoffPlan.blocked('screening-asset-manifest-incomplete', decisions,
                                       [], missing=record.key)
        items.append({'id': record.key, 'package': asset, 'license': licence,
                      'license_until': record.until, 'format': wording(package.get('container', ''), 'container', 32),
                      'drift_ms': decision.drift_ms, 'fps': number(package.get('fps', 0), 'package frame rate', 10, 120),
                      'language': need.language, 'accessibility': list(need.accessibility),
                      'cut': decision.package_cut, 'strategy': decision.strategy,
                      'within_tolerance': decision.within_tolerance, 'track': need.identity})
        quota_demand[licence] = quota_demand.get(licence, 0) + 1
    # Seat availability across concurrent screenings is enforced atomically by
    # the ledger; planning only reports each licence's demand for this handoff.
    checks = ('confirm-language-on-preview', 'verify-timecode-after-retime')
    details = {'screening_id': brief.screening_id, 'showtime': brief.showtime,
               'lead_seconds': brief.showtime - query.at,
               'track_count': len(items), 'quota_demand': quota_demand,
               'strategies': sorted({decision.strategy for _, decision, _ in chosen}),
               'coverage': coverage_report(brief, items)}
    return HandoffPlan('release-screening-handoff', tuple(items), tuple(decisions), checks, (), details)


def coverage_report(brief, items):
    languages = {entry['language'] for entry in items}
    accessibility = {flag for entry in items for flag in entry['accessibility']}
    wanted_languages = {need.language for need in brief.needs}
    wanted_accessibility = {flag for need in brief.needs for flag in need.accessibility}
    return {'languages': sorted(languages), 'required_languages': sorted(wanted_languages),
            'languages_covered': wanted_languages <= languages,
            'accessibility': sorted(accessibility),
            'required_accessibility': sorted(wanted_accessibility),
            'accessibility_covered': wanted_accessibility <= accessibility}
