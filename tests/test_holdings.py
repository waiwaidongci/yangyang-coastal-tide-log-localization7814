"""Holdings allotment: two whole volumes per repository, flood recovery, and
concurrent read-back of one pinned order."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import itertools
import time
import unittest

from service.application import Application
from service.domain import holdings, projection, workflow
from service.errors import ServiceError


def entry(entity, station, aliases, day, slot='am', revision=1, scope='grey-cove',
          calendar='gregorian'):
    return {'id': entity, 'revision': revision, 'scope': scope, 'station': station,
            'aliases': aliases, 'calendar': calendar, 'printed_day': day,
            'slot': slot, 'folio': f'{station} folio'}


def session_row(entity, station, day, aliases=None, slot='am', revision=1):
    return entry(entity, station, aliases or [f'name {station}'], day, slot, revision)


class HoldingsCase(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Application(Path(folder.name) / 'holdings.db', workflow.configure,
                               workflow.ACTIONS, workflow.REPLAY_ACTIONS,
                               workflow.READ_ONLY_ACTIONS)

    def publish(self, edition, entries, expected):
        self.app.dispatch('stage-tide-ledger',
                          {'edition': edition, 'source': 'holdings fixture', 'entries': entries})
        return self.app.dispatch('publish-tide-catalog',
                                 {'edition': edition, 'expected_generation': expected})[0]

    def issue(self, order, libraries=None):
        request = {'order': order, 'scope': 'grey-cove'}
        if libraries is not None:
            request['libraries'] = libraries
        return self.app.dispatch('issue-holdings-allotment', request)[0]


class DuplicatePageCoverage(HoldingsCase):
    def test_second_copy_of_one_session_counts_once(self):
        # Two pages for the same station, civil day and slot are one session;
        # a copied page must not report an extra held session.
        common = ['1890-02-14']
        self.publish('volume-one', [
            session_row('a-1', 'station-a', '1890-02-14'),
            session_row('a-copy', 'station-a', '1890-02-14'),
            session_row('b-1', 'station-b', '1890-02-14'),
        ], 0)
        with self.app.storage.connection() as db:
            report = projection.coverage_by_edition(db, {'scope': 'grey-cove'})
        self.assertEqual(report['coverage'][0]['active_records'], 3)
        self.assertEqual(report['coverage'][0]['active_sessions'], 2)


class AllotmentOptimization(HoldingsCase):
    def seed(self):
        # V1 {a,b}, V2 {a,b}, V3 {c,d}, V4 {c}, V5 {e}
        self.publish('v1', [session_row('v1a', 'station-a', '1890-02-14'),
                           session_row('v1b', 'station-b', '1890-02-14')], 0)
        self.publish('v2', [session_row('v2a', 'station-a', '1890-02-14'),
                           session_row('v2b', 'station-b', '1890-02-14')], 1)
        self.publish('v3', [session_row('v3c', 'station-c', '1890-02-15'),
                           session_row('v3d', 'station-d', '1890-02-15')], 2)
        self.publish('v4', [session_row('v4c', 'station-c', '1890-02-15')], 3)
        self.publish('v5', [session_row('v5e', 'station-e', '1890-02-16')], 4)

    def test_two_volumes_per_library_and_shared_copy_allowed(self):
        self.seed()
        order = self.issue('order-one')
        self.assertEqual([len(item['volumes']) for item in order['libraries']], [2, 2])
        left, right = order['libraries']
        self.assertNotEqual(left['library'], right['library'])
        # A volume may appear in both libraries; here the session overlap is
        # reached through distinct volumes, which is less redundant, so no
        # physical copy is shared and the order stays equally protective.
        self.assertEqual(order['coverage']['intersection_sessions'], 2)

    def test_shared_volume_is_used_when_it_is_the_only_way_to_keep_more(self):
        # v1 {a,b} and v2 {a,b}: sharing one volume is the only placement that
        # keeps a,b in both repositories.
        self.publish('v1', [session_row('v1a', 'station-a', '1890-02-14'),
                           session_row('v1b', 'station-b', '1890-02-14')], 0)
        self.publish('v2', [session_row('v2a', 'station-a', '1890-02-14'),
                           session_row('v2b', 'station-b', '1890-02-14')], 1)
        order = self.issue('shared-order')
        left, right = order['libraries']
        self.assertEqual(order['coverage']['intersection_sessions'], 2)
        self.assertEqual(left['volumes'], right['volumes'])

    def test_placement_maximizes_union_then_intersection(self):
        self.seed()
        order = self.issue('order-one')
        self.assertEqual(order['coverage']['union_sessions'], 5)
        self.assertEqual(order['coverage']['intersection_sessions'], 2)
        # No other placement keeps more of either measure without losing the
        # other: the chosen key is lexicographically best over every placement.
        with self.app.storage.connection() as db:
            volumes, _ = holdings.catalog_volumes(db, order['generation'], 'grey-cove')
        sessions = {volume['edition']: volume['sessions'] for volume in volumes.values()}
        best = None
        for first in itertools.combinations(sorted(sessions), 2):
            one = set().union(*(sessions[key] for key in first))
            for second in itertools.combinations(sorted(sessions), 2):
                two = set().union(*(sessions[key] for key in second))
                key = (len(one | two), len(one & two), -len(set(first) & set(second)))
                best = key if best is None else max(best, key)
        self.assertEqual((order['coverage']['union_sessions'],
                          order['coverage']['intersection_sessions']), best[:2])

    def test_read_back_repeats_the_issue_generation_and_sessions(self):
        self.seed()
        issued = self.issue('order-one')
        read_back = self.app.dispatch('read-holdings-allotment', {'order': 'order-one'})[0]
        self.assertEqual(read_back['generation'], issued['generation'])
        self.assertEqual(read_back['libraries'], issued['libraries'])
        self.assertEqual(read_back['coverage'], issued['coverage'])

    def test_order_identifier_cannot_be_reused(self):
        self.seed()
        self.issue('order-one')
        with self.assertRaises(ServiceError) as caught:
            self.issue('order-one')
        self.assertEqual(caught.exception.code, 'holdings_order_exists')

    def test_allotment_needs_two_whole_volumes(self):
        self.publish('only', [session_row('a', 'station-a', '1890-02-14')], 0)
        with self.assertRaises(ServiceError) as caught:
            self.issue('too-few')
        self.assertEqual(caught.exception.code, 'insufficient_volumes')


class FloodRecovery(HoldingsCase):
    def seed(self):
        # Three disjoint volumes: v1 {a,b}, v2 {c,d}, v3 {e,f}. With two
        # volumes per repository the best placement is north=(v1,v2) and
        # south=(v1,v3): six sessions retained, only v1's a,b held twice.
        self.publish('v1', [session_row('v1a', 'station-a', '1890-02-14'),
                           session_row('v1b', 'station-b', '1890-02-14')], 0)
        self.publish('v2', [session_row('v2c', 'station-c', '1890-02-15'),
                           session_row('v2d', 'station-d', '1890-02-15')], 1)
        self.publish('v3', [session_row('v3e', 'station-e', '1890-02-16'),
                           session_row('v3f', 'station-f', '1890-02-16')], 2)

    def lookup(self, name, day, slot='am'):
        return self.app.dispatch('locate-tide-observation',
                                 {'scope': 'grey-cove', 'name': name, 'printed_day': day,
                                  'calendar': 'gregorian', 'slot': slot})[0]

    def test_recovery_keeps_only_surviving_volumes(self):
        self.seed()
        order = self.issue('flood-order')
        north, south = order['libraries']
        self.assertEqual(north['volumes'], ['v1', 'v2'])
        self.assertEqual(south['volumes'], ['v1', 'v3'])
        self.assertEqual((order['coverage']['union_sessions'],
                          order['coverage']['intersection_sessions']), (6, 2))
        head = order['generation']
        result = self.app.dispatch('recover-holdings-allotment',
                                   {'order': 'flood-order', 'flooded': north['library'],
                                    'expected_generation': head})[0]
        self.assertEqual(result['generation'], head + 1)
        self.assertEqual(result['recovered_from'], head)
        self.assertEqual(result['surviving_library'], south['library'])
        self.assertEqual(result['surviving_volumes'], ['v1', 'v3'])
        # v2 existed only at the flooded repository, so c and d are gone for
        # good; a and b survived through the shared v1 and e,f through v3.
        lost = {row['station'] for row in result['lost_session_list']}
        self.assertEqual(lost, {'station-c', 'station-d'})
        self.assertEqual(result['lost_sessions'], 2)
        self.assertEqual(result['kept_sessions'], 4)
        for station in ('station-c', 'station-d'):
            self.assertEqual(self.lookup(f'name {station}', self.day_for(station))['outcome'],
                             'no_observation_at_civil_date')
        for station in ('station-a', 'station-b', 'station-e', 'station-f'):
            self.assertEqual(self.lookup(f'name {station}', self.day_for(station))['outcome'],
                             'observation_located')

    @staticmethod
    def day_for(station):
        return {'station-a': '1890-02-14', 'station-b': '1890-02-14',
                'station-c': '1890-02-15', 'station-d': '1890-02-15',
                'station-e': '1890-02-16', 'station-f': '1890-02-16'}[station]

    def test_late_delivery_does_not_enter_the_pinned_order(self):
        self.seed()
        order = self.issue('flood-order')
        # A late volume arrives after the order and is published at the head.
        self.publish('late-volume', [session_row('late', 'station-late', '1890-02-17')], 3)
        result = self.app.dispatch('recover-holdings-allotment',
                                   {'order': 'flood-order',
                                    'flooded': order['libraries'][0]['library'],
                                    'expected_generation': 4})[0]
        self.assertEqual(result['recovered_from'], order['generation'])
        self.assertEqual(self.lookup('name station-late', '1890-02-17')['outcome'],
                         'no_observation_at_civil_date')
        self.assertEqual(result['kept_sessions'], len(result['surviving_session_list']))
        read_back = self.app.dispatch('read-holdings-allotment', {'order': 'flood-order'})[0]
        self.assertEqual(read_back['generation'], order['generation'])
        self.assertNotIn('late-volume', {volume['edition'] for volume in read_back['catalog']})

    def test_repeated_flood_notice_replays_one_recovery(self):
        self.seed()
        order = self.issue('flood-order')
        flooded = order['libraries'][0]['library']
        first = self.app.dispatch('recover-holdings-allotment',
                                  {'order': 'flood-order', 'flooded': flooded,
                                   'expected_generation': order['generation']})[0]
        again = self.app.dispatch('recover-holdings-allotment',
                                  {'order': 'flood-order', 'flooded': flooded,
                                   'expected_generation': first['generation']})[0]
        self.assertEqual(again['generation'], first['generation'])
        self.assertFalse(again['created'])

    def test_unknown_repository_is_rejected(self):
        self.seed()
        order = self.issue('flood-order')
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('recover-holdings-allotment',
                              {'order': 'flood-order', 'flooded': 'elsewhere',
                               'expected_generation': order['generation']})
        self.assertEqual(caught.exception.code, 'library_not_in_order')


class ConcurrentReadBack(HoldingsCase):
    def test_twelve_reads_agree_and_finish_under_180ms(self):
        for number in range(12):
            station = f'station-{number:02d}'
            self.publish(f'volume-{number}', [
                session_row(f'{station}-a', station, '1890-02-14'),
                session_row(f'{station}-b', f'{station}-b', '1890-02-14'),
            ], number)
        order = self.issue('read-order')
        before = len(self.app.recent_actions(100))
        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(
                lambda _: self.app.dispatch('read-holdings-allotment', {'order': 'read-order'})[0],
                range(12)))
        elapsed_ms = (time.perf_counter() - start) * 1000
        self.assertLess(elapsed_ms, 180, f'12 concurrent read-backs took {elapsed_ms:.1f} ms')
        self.assertEqual({item['generation'] for item in results}, {order['generation']})
        self.assertEqual({tuple(lib['volumes']) for item in results for lib in item['libraries']},
                         {tuple(lib['volumes']) for lib in order['libraries']})
        self.assertEqual({item['coverage']['union_sessions'] for item in results},
                         {order['coverage']['union_sessions']})
        # Read-backs take no write lock and add no audit rows.
        self.assertEqual(len(self.app.recent_actions(100)), before)


if __name__ == '__main__':
    unittest.main()
