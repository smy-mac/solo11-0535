import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pile_driving.storage import Store

ROOT = Path(__file__).resolve().parents[1]

HAMMER = {"id": "hc", "eta": 1, "rho": 1, "K0": 2, "k": 1, "xmax": 1, "L": 10}
SOIL = {"id": "sc", "n_min": 1, "N_stop": 3, "Rmin": 1}
LAYERS = [{"id": "base", "top": 0, "bottom": 40, "R0": 1000, "H": 0, "g": 0, "q": 1}]


def training(key, peak=100):
    return {
        "scenario_id": key, "mode": "drive", "source_id": "synthetic-training", "minute": 0,
        "hammer": HAMMER, "pad_id": "pad-1", "soil": SOIL,
        "joint": {"id": "jc", "alpha": 1, "beta": 1, "Ssoft": 0, "Shard": peak,
                  "Dlimit": 100, "Q": 14, "smax": 1, "T": 5},
        "joint_id": "joint-1", "pile_id": "pile-1", "z": 0, "layers": LAYERS,
    }


HITS = [
    {"fact_id": "A", "minute": 0, "Eset": 2},
    {"fact_id": "B", "minute": 0, "Eset": 8},
    {"fact_id": "C", "minute": 1, "Eset": 4},
    {"fact_id": "D", "minute": 1, "Eset": 10},
]


class Reconciliation(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / 'reconcile.sqlite'

    def cli(self, *args, payload=None, code=0):
        result = subprocess.run([sys.executable, '-B', '-m', 'pile_driving', '--db', str(self.db), *args],
                                cwd=ROOT, text=True, input=None if payload is None else json.dumps(payload),
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        return json.loads(result.stdout)

    def init(self, *setups):
        self.cli('init')
        for setup in setups:
            self.cli('seed', '--file', '-', payload=setup)

    @staticmethod
    def event(key, version, rid, fact, minute, **extra):
        return dict(scenario_id=key, request_id=rid, expected_version=version,
                    minute=minute, fact_id=fact, **extra)

    def open(self, key, hits=HITS, depth=None, policy='capacity', version=0, rid='open', fact='sheet-1',
             minute=2, code=0):
        return self.cli('drive', 'open', '--file', '-', code=code,
                        payload=self.event(key, version, rid, fact, minute, hits=hits, depth=depth,
                                           policy=policy))

    def witness(self, key, version, relation, hit, other, minute=2, rid='w1', fact='wit-1', code=0):
        return self.cli('drive', 'witness', '--file', '-', code=code,
                        payload=self.event(key, version, rid, fact, minute,
                                           hit_id=hit, relation=relation, other_id=other))

    def query(self, key):
        return self.cli('reconcile', 'query', '--scenario', key)

    def show(self, key):
        return self.cli('drive', 'show', '--scenario', key)['projection']

    # ------------------------------------------------------------------ order enumeration

    def test_unwitnessed_orders_and_capacity_questions(self):
        self.init(training('recon'))
        opened = self.open('recon')['result']
        self.assertEqual(opened['possible_depths'], [10, 13, 15, 18])
        self.assertEqual([(item['order'], item['depth']) for item in opened['explanations']],
                         [(['A', 'B', 'C', 'D'], 10), (['A', 'B', 'D', 'C'], 15),
                          (['B', 'A', 'C', 'D'], 13), (['B', 'A', 'D', 'C'], 18)])
        self.assertEqual(opened['confirmed'], [])
        # static capacity may reach Q for 15/18 only, but that is not a static test pass.
        self.assertEqual([item['capacity']['passes'] for item in opened['explanations']],
                         [False, True, False, True])

        capacity = self.query('recon')
        self.assertEqual(capacity['static_test'], 'NOT_PERFORMED')
        self.assertEqual(capacity['recommended']['ask'], 'C 是否在 D 之前')
        self.assertTrue(capacity['recommended']['capacity_reliable'])
        before = next(branch for branch in capacity['recommended']['branches'] if branch['relation'] == 'before')
        after = next(branch for branch in capacity['recommended']['branches'] if branch['relation'] == 'after')
        self.assertEqual((before['capacity_verdict'], before['possible_depths'], before['confirmed']),
                         ('LOW', [10, 13], 0))
        self.assertEqual((after['capacity_verdict'], after['possible_depths'], after['confirmed']),
                         ('PASS', [15, 18], 0))

        entries = self.cli('reconcile', 'query', '--scenario', 'recon', '--policy', 'entries')
        self.assertEqual(entries['recommended']['ask'], 'A 是否在 B 之前')
        self.assertEqual(entries['recommended']['min_confirmed'], 2)
        self.assertEqual(entries['recommended']['branches'][0]['capacity_verdict'], 'MIXED')

        self.assertEqual([item['ask'] for item in capacity['questions']],
                         ['C 是否在 D 之前', 'A 是否在 B 之前'])

    def test_opening_with_proven_depth_and_bad_sheets(self):
        self.init(training('proven'), training('bad9'), training('badmany'), training('dup'))
        opened = self.open('proven', depth=15)['result']
        self.assertEqual(opened['possible_depths'], [15])
        self.assertEqual([item['order'] for item in opened['explanations']], [['A', 'B', 'D', 'C']])
        self.assertEqual(self.open('bad9', depth=9, rid='bad', fact='sheet-bad',
                                   code=2)['reason'], 'DEPTH_UNEXPLAINED')
        too_many = [dict(fact_id=f'h{n}', minute=0, Eset=2) for n in range(9)]
        self.assertEqual(self.open('badmany', hits=too_many, rid='many', fact='sheet-many',
                                   code=3)['reason'], 'SHEET_HITS')
        clash = self.open('dup', hits=[{"fact_id": "A", "minute": 0, "Eset": 2},
                                      {"fact_id": "A", "minute": 1, "Eset": 2}],
                          rid='dup', fact='sheet-dup', code=3)
        self.assertEqual(clash['reason'], 'SHEET_HIT_USED')
        self.assertEqual(self.show('dup')['reconciliations'], {})

    def test_low_peak_excludes_orders_that_push_after_lock(self):
        self.init(training('recon5', peak=5), training('tall', peak=5))
        opened = self.open('recon5')['result']
        self.assertEqual(opened['possible_depths'], [10])
        self.assertEqual([item['order'] for item in opened['explanations']], [['A', 'B', 'C', 'D']])
        # B before A would lock the joint with a 6 MPa first hit, so A cannot follow.
        rejected = self.witness('recon5', 1, 'before', 'B', 'A', code=2)
        self.assertEqual(rejected['reason'], 'SHEET_WITNESS_INVALID')
        self.assertEqual(self.query('recon5')['header']['witnesses'], [])
        self.assertEqual(len(self.show('recon5')['reconciliations']), 1 + 4)  # pending plus four hits
        # The depth that only a locked continuation could reach is refused at opening time.
        self.assertEqual(self.open('tall', depth=15, rid='tall', fact='sheet-tall',
                                   code=2)['reason'], 'DEPTH_UNEXPLAINED')
        # The C-before-D witness remains answerable even where B-before-A is impossible.
        self.assertEqual(self.cli('reconcile', 'query', '--scenario', 'recon5')['status'], 'PENDING')

    # ------------------------------------------------------------------ witness and blocking

    def test_witness_forecloses_and_blocks_next_hit(self):
        self.init(training('recon'))
        self.open('recon')
        confirmed = self.witness('recon', 1, 'before', 'B', 'A')['result']
        self.assertEqual(confirmed['possible_depths'], [13, 18])
        self.assertEqual([item['fact_id'] for item in confirmed['confirmed']], ['A', 'B'])
        self.assertEqual([(item['fact_id'], item['penetration']) for item in confirmed['confirmed']],
                         [('A', 8), ('B', 6)])
        self.assertEqual(confirmed['foreclosed'], ['A>B>C>D', 'A>B>D>C'])

        status = self.query('recon')
        self.assertEqual(status['possible_depths'], [13, 18])
        self.assertEqual(status['recommended']['ask'], 'C 是否在 D 之前')
        # Historic queries replay the sheet at that cutoff, not the sealed ledger.
        historic = self.cli('reconcile', 'query', '--scenario', 'recon', '--sequence', '2')
        self.assertEqual((historic['status'], historic['possible_depths']), ('PENDING', [13, 18]))

        blocked = self.cli('drive', 'hit', '--file', '-', code=2,
                           payload=self.event('recon', 2, 'h1', 'X', 2, Eset=8))
        self.assertEqual(blocked['reason'], 'RECONCILIATION_PENDING')
        projection = self.show('recon')
        self.assertEqual((len(projection['energy']), len(projection['impacts']),
                          projection['soil_state']['current']['z']), (0, 0, 0))

        forecast = self.cli('reconcile', 'forecast', '--file', '-',
                            payload={"scenario_id": "recon", "minute": 2, "Eset": 8})
        self.assertEqual(forecast['status'], 'PREDICTED')
        self.assertEqual(forecast['result']['possible_depths'], [15, 20])
        self.assertEqual((forecast['result']['damage_min'], forecast['result']['damage_max']), ('15', '20'))
        # A forecast is read-only: no event, version, or projection movement.
        after = self.show('recon')
        self.assertEqual((after['reconciliations']['pending']['id'], len(after['energy'])), ('sheet-1', 0))

    def test_conflicting_depth_then_seal_and_continue(self):
        self.init(training('recon'))
        self.open('recon')
        self.witness('recon', 1, 'before', 'B', 'A')
        conflict = self.cli('drive', 'seal', '--file', '-', code=2,
                            payload=self.event('recon', 2, 's1', 'seal-1', 2, depth=15))
        self.assertEqual(conflict['reason'], 'SHEET_DEPTH_CONFLICT')
        unchanged = self.query('recon')
        self.assertEqual(unchanged['possible_depths'], [13, 18])
        self.assertEqual(unchanged['header']['witnesses'][0]['hit_id'], 'B')
        self.assertEqual(self.show('recon')['reconciliations']['pending']['id'], 'sheet-1')

        sealed = self.cli('drive', 'seal', '--file', '-',
                          payload=self.event('recon', 2, 's2', 'seal-2', 2, depth=18))['result']
        self.assertEqual(sealed['order'], ['B', 'A', 'D', 'C'])
        self.assertEqual([(item['fact_id'], item['minute'], item['penetration'], item['damage'])
                          for item in sealed['committed']],
                         [('B', 0, 6, '6'), ('A', 0, 8, '8'), ('D', 1, 14, '14'), ('C', 1, 18, '18')])
        self.assertEqual(sealed['static_test'], 'NOT_PERFORMED')

        projection = self.show('recon')
        self.assertEqual(sorted(projection['energy']), ['A', 'B', 'C', 'D'])
        self.assertEqual({key: value['minute'] for key, value in projection['energy'].items()},
                         {'A': 0, 'B': 0, 'C': 1, 'D': 1})
        self.assertEqual(projection['soil_state']['current']['z'], 18)
        self.assertEqual(projection['joints']['joint-1']['d'], '18')

        hit = self.cli('drive', 'hit', '--file', '-',
                       payload=self.event('recon', 3, 'h2', 'X', 2, Eset=8))['result']
        self.assertEqual((hit['penetration']['end'], int(hit['impact']['d'])), (20, 20))
        after = self.show('recon')
        self.assertEqual(sorted(after['energy']), ['A', 'B', 'C', 'D', 'X'])
        self.assertEqual(after['joints']['joint-1']['d'], '20')
        self.assertEqual(after['pads']['pad-1']['w'], 5)
        self.assertEqual(self.cli('audit', '--scenario', 'recon')['status'], 'OK')
        # Past the seal the sheet is gone: rejected openings leave no orphan rows.
        self.assertEqual(self.cli('drive', 'open', '--file', '-', code=2, payload=self.event(
            'recon', 4, 'late', 'late-sheet', 3, hits=[{"fact_id": "M", "minute": 3, "Eset": 2}],
            policy='entries', depth=7))['reason'], 'DEPTH_UNEXPLAINED')
        self.assertEqual(self.show('recon')['reconciliations'].keys(), {'sheet-1:receipt', 'sheet-1:witness:wit-1'})

        # The sealed facts and minutes cannot be occupied or rewritten by later reports.
        for fact_id in ('B', 'seal-2'):
            fact = self.cli('drive', 'hit', '--file', '-', code=3,
                            payload=self.event('recon', 4, 'reuse-'+fact_id, fact_id, 2, Eset=8))
            self.assertEqual(fact['reason'], 'FACT_CONFLICT')

    def test_fault_mid_seal_keeps_sheet_then_receipt_replays(self):
        self.init(training('recon'))
        self.open('recon')
        self.witness('recon', 1, 'before', 'B', 'A')

        written = []

        def interrupt(table):
            written.append(table)
            if table == 'joints':
                raise sqlite3.OperationalError('injected interruption')

        with Store(self.db, fault=interrupt) as store, self.assertRaises(sqlite3.OperationalError):
            store.submit('drive.seal', self.event('recon', 2, 's1', 'seal-1', 2, depth=18))
        pending = self.show('recon')
        self.assertEqual(pending['reconciliations']['pending']['id'], 'sheet-1')
        self.assertEqual(pending['reconciliations']['pending']['depth'], None)
        self.assertEqual((len(pending['energy']), len(pending['impacts'])), (0, 0))
        with sqlite3.connect(self.db) as db:
            for table in ('energy', 'penetrations', 'segments', 'impacts'):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM reconciliations').fetchone()[0], 6)

        retried = self.cli('drive', 'seal', '--file', '-',
                           payload=self.event('recon', 2, 's1', 'seal-1', 2, depth=18))
        original = retried
        self.assertEqual(retried['result']['order'], ['B', 'A', 'D', 'C'])
        reopened = self.cli('drive', 'seal', '--file', '-',
                            payload=self.event('recon', 2, 's1', 'seal-1', 2, depth=18))
        self.assertEqual(reopened, original)
        alias = self.cli('drive', 'seal', '--file', '-',
                         payload=self.event('recon', 2, 's2', 'seal-1', 2, depth=18))
        self.assertEqual(alias['receipt'], original['receipt'])
        self.assertEqual(alias['result'], original['result'])

    def test_zero_penetration_hit_still_uses_pad_and_joint(self):
        hits = [{"fact_id": "P", "minute": 0, "Eset": 3},
                {"fact_id": "Q", "minute": 0, "Eset": "1/2"},
                {"fact_id": "R", "minute": 0, "Eset": 3}]
        self.init(training('zero'))
        self.open('zero', hits=hits)
        self.witness('zero', 1, 'before', 'P', 'Q', rid='w1', fact='wit-1')
        self.witness('zero', 2, 'before', 'Q', 'R', rid='w2', fact='wit-2')
        sealed = self.cli('drive', 'seal', '--file', '-',
                          payload=self.event('zero', 3, 's1', 'seal-1', 2, depth=4))['result']
        self.assertEqual(sealed['order'], ['P', 'Q', 'R'])
        projection = self.show('zero')
        # Q penetrates nothing yet still wears the pad and books joint damage.
        self.assertEqual(projection['penetrations']['Q']['penetration'], 0)
        self.assertEqual(projection['energy']['Q']['B'], '1/2')
        self.assertEqual(projection['pads']['pad-1']['w'], 3)
        self.assertEqual(projection['joints']['joint-1']['d'], '5')

    def test_equal_depth_orders_still_need_entry_agreement(self):
        hits = [{"fact_id": f, "minute": 0, "Eset": 8} for f in "XYZ"]
        self.init(training('flat'))
        self.open('flat', hits=hits)
        opened = self.query('flat')
        self.assertEqual(opened['possible_depths'], [15])
        self.assertEqual(len(opened['explanations']), 6)
        self.assertEqual(opened['confirmed'], [])
        # A pair that is already fixed by every explanation is not worth asking.
        self.witness('flat', 1, 'before', 'X', 'Y')
        after = self.query('flat')
        # X/Y is settled, so neither X/Z nor Y/Z alone can close the Z question.
        self.assertEqual([item['ask'] for item in after['questions']],
                         ['X 是否在 Z 之前', 'Y 是否在 Z 之前'])
        self.assertEqual(self.shuffle_orders(opened['explanations']), 6)
        # One witness leaves X>Y>Z and X>Z>Y: same depth, different per-hit entries.
        conflict = self.cli('drive', 'seal', '--file', '-', code=2,
                            payload=self.event('flat', 2, 's1', 'seal-1', 2, depth=15))
        self.assertEqual(conflict['reason'], 'SHEET_AMBIGUOUS')
        self.assertEqual((len(self.show('flat')['energy']), self.query('flat')['possible_depths']), (0, [15]))

    @staticmethod
    def shuffle_orders(explanations):
        return len({tuple(item['order']) for item in explanations})

    def test_legacy_scenario_without_sheet_still_drives(self):
        setup = dict(training('legacy'))
        setup['mode'] = 'drive'
        self.init(setup)
        self.assertEqual(self.cli('reconcile', 'query', '--scenario', 'legacy')['status'], 'NONE')
        hit = self.cli('drive', 'hit', '--file', '-',
                       payload=self.event('legacy', 0, 'h1', 'f1', 0, Eset=12))['result']
        self.assertEqual((hit['penetration']['end'], hit['impact']['sigma']), (10, '10'))


if __name__ == '__main__':
    unittest.main()
