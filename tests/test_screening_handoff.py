from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

from captionshelf.domain import InputError
from captionshelf.screening_handoff.contracts import QuotaExceeded
from tests.runtime_data import CaseData


def record(card_id, language, *, cut='', drift_ms=20, accessibility=(), licence='MUS-23-C',
           retime_lead_seconds=1800, quality=0.8, checks=12):
    return {'action': 'upsert', 'id': card_id, 'at': 11900,
            'record': {
                'id': card_id, 'label': f'Tidal ships {language} {card_id}', 'group': 'master',
                'text': 'Tidal ships exhibition', 'tags': ['closed caption'], 'roles': [],
                'begin': 9600, 'until': 21600, 'updated': 11900,
                'meta': {'language': language, 'program': 'tidal ships',
                         'asset_ref': f'ASSET-{card_id}', 'license_ref': licence,
                         'container': 'srt', 'fps': 25, 'drift_ms': drift_ms,
                         'devices': ['dcp'], 'quality': quality, 'checks': checks,
                         'cut': cut, 'accessibility': list(accessibility),
                         'retime_lead_seconds': retime_lead_seconds}}}


def screening_request(tracks, showtime, *, screening_id='screen-a', limit=10, drift=150,
                      rehearsal_cut='theatrical'):
    return {'text': 'tidal ships', 'limit': limit,
            'context': {'language': 'zh-hans', 'format': 'srt', 'fps': 25, 'device': 'dcp',
                        'max_drift_ms': drift, 'showtime': showtime,
                        'rehearsal_cut': rehearsal_cut, 'screening_id': screening_id,
                        'tracks': tracks}}


class TestScreeningHandoff(CaseData):
    def publish_cards(self, *cards, config=None, licenses=None, withdraw_native=False):
        cursor = self.desk.store.status()['cursor']
        changes = list(cards)
        if withdraw_native:
            changes.insert(0, {'action': 'withdraw', 'id': 'cap-27', 'at': 11900})
        patch = {'changes': changes}
        if config is not None:
            patch['config'] = config
        if licenses is not None:
            patch['licenses'] = licenses
        return self.desk.publish({'expected_cursor': cursor, 'effective': 11950, 'patch': patch})

    def test_multi_track_jointly_covers_languages_and_accessibility(self):
        self.publish_cards(
            record('zh-sdh', 'zh-hans', cut='theatrical', accessibility=['sdh']),
            record('en-ad', 'en', cut='theatrical', accessibility=['ad'], licence='MUS-14-B'),
            licenses={'MUS-23-C': 4, 'MUS-14-B': 4})
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': ['sdh'], 'cut': 'theatrical'},
             {'language': 'en', 'accessibility': ['ad'], 'cut': 'theatrical'}],
            showtime=20000)
        receipt = self.desk.decide(brief, self.actor)
        self.assertEqual(receipt['status'], 'release-screening-handoff')
        self.assertEqual(len(receipt['items']), 2)
        coverage = receipt['details']['coverage']
        self.assertTrue(coverage['languages_covered'])
        self.assertTrue(coverage['accessibility_covered'])
        self.assertEqual(receipt['device_reservations']['active_by_licence'],
                         {'MUS-14-B': 1, 'MUS-23-C': 1})

    def test_cross_cut_drift_outside_tolerance_never_issues(self):  # 规则四
        self.publish_cards(record('zh-alt', 'zh-hans', cut='director-cut', drift_ms=500),
                           withdraw_native=True)
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'}], showtime=20000)
        receipt = self.desk.decide(brief, self.actor)
        self.assertEqual(receipt['status'], 'manual-review')
        self.assertEqual(receipt['items'], [])
        self.assertEqual(receipt['checks'], ['screening-track-coverage-incomplete'])
        self.assertTrue(any(decision['reason'] == 'cross-cut-drift-outside-tolerance'
                            for decision in receipt['track_decisions']))

    def test_far_from_showtime_switches_version_and_rehearses(self):  # 规则二：换版彩排
        self.publish_cards(record('zh-alt', 'zh-hans', cut='director-cut', drift_ms=40),
                           config={'screening': {'rehearsal_lead_seconds': 3600,
                                                 'retime_lead_seconds': 1800}},
                           withdraw_native=True)
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'}],
            showtime=self.demo['clock'] + 7200)
        receipt = self.desk.decide(brief, self.actor)
        self.assertEqual(receipt['status'], 'release-screening-handoff')
        self.assertEqual(receipt['items'][0]['strategy'], 'switch-version-rehearse')

    def test_close_to_showtime_keeps_version_and_retimes_borrowed_track(self):  # 规则二：保留原版重校时
        self.publish_cards(record('zh-alt', 'zh-hans', cut='director-cut', drift_ms=40),
                           config={'screening': {'rehearsal_lead_seconds': 3600,
                                                 'retime_lead_seconds': 1800}},
                           withdraw_native=True)
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'}],
            showtime=self.demo['clock'] + 2400)
        receipt = self.desk.decide(brief, self.actor)
        self.assertEqual(receipt['status'], 'release-screening-handoff')
        self.assertEqual(receipt['items'][0]['strategy'], 'keep-version-retime')

    def test_no_lead_for_rehearsal_or_retime_goes_manual(self):
        self.publish_cards(
            record('zh-alt', 'zh-hans', cut='director-cut', drift_ms=40, retime_lead_seconds=1800),
            config={'screening': {'rehearsal_lead_seconds': 3600,
                                  'retime_lead_seconds': 1800}},
            withdraw_native=True)
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'}],
            showtime=self.demo['clock'] + 120)
        receipt = self.desk.decide(brief, self.actor)
        self.assertEqual(receipt['status'], 'manual-review')
        self.assertTrue(any(decision['reason'] == 'insufficient-lead-for-rehearsal-or-retime'
                            for decision in receipt['track_decisions']))

    def test_missing_language_leaves_explicit_uncovered_need(self):  # 规则三
        self.publish_cards(record('zh-sdh', 'zh-hans', cut='theatrical', accessibility=['sdh']))
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': ['sdh'], 'cut': 'theatrical'},
             {'language': 'en', 'accessibility': ['ad'], 'cut': 'theatrical'}],
            showtime=20000)
        receipt = self.desk.decide(brief, self.actor)
        self.assertEqual(receipt['status'], 'manual-review')
        self.assertEqual(receipt['uncovered'],
                         [{'language': 'en', 'accessibility': ['ad'], 'cut': 'theatrical'}])

    def test_concurrent_screenings_cannot_exceed_licence_quota(self):  # 规则五
        self.publish_cards(record('zh-one', 'zh-hans', cut='theatrical'),
                           licenses={'MUS-23-C': 1})
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'}],
            showtime=20000, screening_id='screen-a')
        other = deepcopy(brief)
        other['context']['screening_id'] = 'screen-b'
        first = self.desk.decide(brief, self.actor)
        self.assertEqual(first['status'], 'release-screening-handoff')
        with self.assertRaisesRegex(QuotaExceeded, 'MUS-23-C'):
            self.desk.decide(other, self.actor)
        overview = self.desk.store.checkout_overview(self.demo['clock'])
        self.assertEqual(overview['active_by_licence'], {'MUS-23-C': 1})

    def test_reissuing_same_screening_replaces_instead_of_duplicating_seats(self):
        self.publish_cards(record('zh-one', 'zh-hans', cut='theatrical'),
                           licenses={'MUS-23-C': 1})
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'}],
            showtime=20000, screening_id='screen-a')
        self.desk.decide(brief, self.actor)
        again = self.desk.decide(deepcopy(brief), self.actor)
        self.assertEqual(again['device_reservations']['active_by_licence'], {'MUS-23-C': 1})
        self.assertEqual(len(again['device_reservations'].get('checkouts', [])), 0)

    def test_release_allows_the_next_screening_to_checkout(self):
        self.publish_cards(record('zh-one', 'zh-hans', cut='theatrical'),
                           licenses={'MUS-23-C': 1})
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'}],
            showtime=20000, screening_id='screen-a')
        self.desk.decide(brief, self.actor)
        release = self.desk.release({'release': {'screening_id': 'screen-a'}})
        self.assertEqual(release['released'], 1)
        next_brief = deepcopy(brief)
        next_brief['context']['screening_id'] = 'screen-b'
        follow = self.desk.decide(next_brief, self.actor)
        self.assertEqual(follow['status'], 'release-screening-handoff')

    def test_quota_enforcement_is_serialised_under_race(self):
        self.publish_cards(record('zh-one', 'zh-hans', cut='theatrical'),
                           licenses={'MUS-23-C': 1})

        def attempt(index):
            brief = screening_request(
                [{'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'}],
                showtime=20000, screening_id=f'race-{index}')
            try:
                return self.desk.decide(brief, self.actor)['status']
            except QuotaExceeded:
                return 'quota-blocked'

        with ThreadPoolExecutor(max_workers=4) as workers:
            outcomes = list(workers.map(attempt, range(4)))
        self.assertEqual(outcomes.count('release-screening-handoff'), 1)
        self.assertEqual(outcomes.count('quota-blocked'), 3)

    def test_showtime_in_the_past_is_rejected(self):
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'}],
            showtime=self.demo['clock'] - 10)
        with self.assertRaisesRegex(InputError, 'showtime'):
            self.desk.decide(brief, self.actor)

    def test_duplicate_track_need_is_rejected_at_intake(self):
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'},
             {'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'}],
            showtime=20000)
        with self.assertRaisesRegex(InputError, 'duplicated track need'):
            self.desk.decide(brief, self.actor)

    def test_same_cut_drift_outside_tolerance_goes_manual(self):
        self.publish_cards(
            record('zh-loose', 'zh-hans', cut='theatrical', drift_ms=900),
            withdraw_native=True)
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'}],
            showtime=20000, drift=150)
        receipt = self.desk.decide(brief, self.actor)
        self.assertEqual(receipt['status'], 'manual-review')
        self.assertTrue(any(decision['reason'] == 'same-cut-drift-outside-tolerance'
                            for decision in receipt['track_decisions']))
