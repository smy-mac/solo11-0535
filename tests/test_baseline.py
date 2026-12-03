import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from pile_driving import hammer, soil, joint
from pile_driving.model import Invalid
from pile_driving.storage import Store

ROOT = Path(__file__).resolve().parents[1]
SEEDS = json.loads((ROOT / 'fixtures/seeds.json').read_text())


class Baseline(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / 'training.sqlite'

    def cli(self, *args, payload=None, code=0):
        result = subprocess.run([sys.executable or '/proc/self/exe', '-B', '-m', 'pile_driving', '--db', str(self.db), *args],
                                cwd=ROOT, text=True, input=None if payload is None else json.dumps(payload),
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        return json.loads(result.stdout)

    def seed(self, key):
        with Store(self.db) as store:
            store.init()
            store.seed(next(item for item in SEEDS if item['scenario_id'] == key))

    def action(self, group, action, event, code=0):
        return self.cli(group, action, '--file', '-', payload=event, code=code)

    @staticmethod
    def event(scenario, version=0, minute=0, rid='r1', fact='f1', **fields):
        return dict(scenario_id=scenario, request_id=rid, expected_version=version,
                    minute=minute, fact_id=fact, **fields)

    def demo(self, case):
        return self.cli('demo', '--case', case)['cases'][case]

    def show(self, key, group='drive'):
        return self.cli(group, 'show', '--scenario', key)['projection']

    def test_sources_in_repository(self):
        for module in (hammer, soil, joint):
            print(module.__file__)
            self.assertEqual(Path(module.__file__).resolve().parent, ROOT / 'pile_driving')

    def test_cross_layer_pad_recovery_and_history(self):
        rows = self.demo('cross-layer')
        first, second = (rows[index]['response']['result'] for index in (0, 1))
        self.assertEqual([x['W'] for x in first['penetration']['segments']], ['6', '3'])
        self.assertEqual((first['energy']['P'], first['energy']['B'], first['energy']['Er']), ('2', '10', '1'))
        self.assertTrue(first['energy']['balanced'])
        self.assertEqual((first['penetration']['end'], first['impact']['sigma']), (4, '12'))
        self.assertEqual((second['energy']['P'], second['energy']['Er'], second['impact']['sigma']), ('3', '0', '9'))
        self.assertEqual(rows[3]['response']['reason'], 'PAD_SPENT')
        self.assertEqual(rows[3]['response']['version'], 1)
        last = rows[-1]['response']['result']
        self.assertEqual((last['energy']['B'], last['impact']['sigma'], last['penetration']['end']), ('10', '12', 7))
        historic = self.cli('drive', 'show', '--scenario', 'cross-1', '--sequence',
                            str(rows[2]['response']['sequence']))['projection']
        self.assertEqual(len(historic['impacts']), 1)
        self.assertEqual(historic['soil_state']['current']['z'], 4)
        projection = self.show('cross-1')
        self.assertEqual((projection['pads']['pad-1']['status'], projection['pads']['pad-1']['w']), ('RETIRED', 1))
        self.assertEqual(set(projection['energy']), set(projection['impacts']))
        self.assertEqual(set(projection['energy']), set(projection['penetrations']))

    def test_refusal_rest_trial_and_reopen(self):
        rows = self.demo('refusal')
        self.assertEqual(rows[0]['response']['result']['penetration']['end'], 2)
        self.assertEqual([x['response']['result']['impact']['sigma'] for x in rows[1:3]], ['6', '3'])
        self.assertEqual(rows[2]['response']['result']['penetration']['status'], 'HOLD')
        self.assertEqual(rows[3]['response']['result']['changes']['base']['after'], '500')
        self.assertEqual(rows[4]['response']['reason'], 'REST_TOO_SHORT')
        before_trial = self.cli('drive', 'show', '--scenario', 'refusal-10', '--sequence',
                                str(rows[5]['response']['sequence']))['projection']
        self.assertEqual(before_trial['pads']['pad-1']['w'], 2)
        trial = rows[6]['response']['result']
        self.assertEqual((trial['energy']['W'], trial['energy']['Er'], trial['impact']['sigma']), ('4', '2', '10'))
        self.assertEqual(trial['penetration']['segments'][0]['R'], '4000')
        with Store(self.db) as store:
            state = store.query('refusal-10', 'drive')['projection']
            self.assertEqual(state['soil_state']['current']['z'], 3)
            self.assertEqual(state['penetrations']['f7']['segments'][0]['R'], '3000')
            self.assertEqual(state['layer_state']['base']['a'], 0)
        failed = rows[13]['response']['result']
        self.assertEqual((failed['penetration']['status'], failed['energy']['Er']), ('HOLD', '3'))
        cutoff = rows[13]['response']['sequence']
        state = self.cli('drive', 'show', '--scenario', 'refusal-7', '--sequence', str(cutoff))['projection']
        self.assertEqual(state['layer_state']['base']['a'], '1000')
        self.assertEqual(state['pads']['pad-1']['w'], 3)
        self.assertEqual(state['soil_state']['current']['rest'], 0)
        self.assertEqual(rows[14]['response']['reason'], 'REST_TOO_SHORT')

    def test_joint_damage_stale_samples_and_recovery(self):
        rows = self.demo('evidence')
        reasons = [x['response']['reason'] for x in rows if x['command'] == 'joint.assess']
        self.assertEqual(reasons, ['QUALIFIED', 'STALE_SAMPLE', 'QUALIFIED', 'SAMPLE_EXPIRED',
                                   'QUALIFIED', 'JOINT_LOCKED', 'STALE_SAMPLE', 'SETTLEMENT_HIGH', 'QUALIFIED'])
        lock = self.show('evidence-lock')
        self.assertEqual(lock['pile']['current']['F'], 3)
        self.assertEqual(lock['soil_state']['current']['z'], 9)
        self.assertEqual(lock['joints']['joint-1']['d'], '4')
        self.assertEqual(lock['joints']['joint-1']['reasons'], ['CUMULATIVE'])
        self.assertEqual(lock['samples']['replacement']['previous_id'], 'settled')
        self.assertEqual(lock['inspections']['check-1']['old_id'], 'joint-1')
        self.assertEqual(lock['candidates']['3']['id'], 'replacement')
        result = self.cli('joint', 'assess', '--scenario', 'evidence-lock')
        self.assertEqual((result['C'], result['evidence_id']), ('18', 'replacement'))
        historical = self.cli('joint', 'assess', '--scenario', 'evidence-lock', '--sequence',
                              str(rows[7]['response']['sequence']))
        self.assertEqual((historical['at'], historical['F'], historical['C']), (0, 0, '6'))

    def test_independent_benches_boundaries(self):
        rows = self.demo('hammer-bench')
        self.assertEqual([x['code'] for x in rows], [2, 0, 2, 0, 0])
        self.assertEqual(rows[0]['response']['reason'], 'WORK_EXCEEDS_BUDGET')
        self.assertEqual(rows[-1]['response']['result']['w_before'], 0)
        soil_rows = self.demo('soil-bench')
        self.assertEqual(soil_rows[0]['response']['result']['end'], 3)
        self.assertEqual(soil_rows[1]['response']['result']['penetration'], 0)
        self.assertEqual((soil_rows[2]['response']['result']['status'], soil_rows[2]['response']['result']['W']), ('END', '27'))
        self.assertEqual(soil_rows[3]['response']['reason'], 'PROFILE_END')
        self.assertEqual((soil_rows[7]['response']['result']['status'], soil_rows[7]['response']['result']['penetration']), ('HOLD', 1))
        self.assertEqual(soil_rows[-1]['response']['result']['status'], 'RUN')
        joint_rows = self.demo('joint-bench')
        self.assertEqual(joint_rows[1]['response']['result']['reasons'], ['PEAK', 'CUMULATIVE'])
        self.assertEqual(joint_rows[3]['response']['reason'], 'INSPECTION_FAILED')
        self.assertEqual(joint_rows[5]['response']['result']['status'], 'HEALTHY')
        self.assertEqual(joint_rows[6]['response']['result']['reasons'], ['CUMULATIVE'])
        self.assertEqual(joint_rows[9]['response']['reason'], 'TEST_LOAD_LOW')

    def test_reopen_then_continue_and_reuse_rejected_fact(self):
        key = 'refusal-10'
        self.seed(key)
        steps = json.loads((ROOT / 'fixtures/actions.json').read_text())['refusal']
        steps = [step for step in steps if step['scenario_id'] == key]
        for item in steps[:-1]:
            event = dict(item)
            group, action = event.pop('command').split('.')
            self.action(group, action, event, event.pop('expect'))
        last = dict(steps[-1])
        last.pop('command')
        last.pop('expect')
        rejected = self.event(key, version=5, minute=1, rid='past', fact=last['fact_id'], Eset=11)
        self.assertEqual(self.action('drive', 'hit', rejected, 3)['reason'], 'TIME_REVERSED')
        persisted = self.show(key)
        self.assertEqual(persisted['soil_state']['current']['z'], 1)
        self.assertEqual(persisted['layer_state']['base']['a'], 0)
        result = self.action('drive', 'hit', last)['result']
        self.assertEqual((result['penetration']['end'], result['energy']['W']), (3, '6'))

        key = 'cross-1'
        self.seed(key)
        self.action('drive', 'hit', self.event(key, Eset=12))
        rejected = self.event(key, 1, rid='blocked', fact='f2', Eset=12)
        self.assertEqual(self.action('drive', 'hit', rejected, 2)['reason'], 'PAD_SPENT')
        self.action('hammer', 'replace', self.event(key, 1, rid='swap', fact='swap', generation=1, new_id='pad-2'))
        self.assertEqual(self.action('drive', 'hit', rejected, 2)['reason'], 'PAD_SPENT')
        retried = self.action('drive', 'hit', dict(rejected, request_id='recovered', expected_version=2))
        self.assertEqual(retried['result']['impact']['sigma'], '12')

    def test_fractional_budget_and_assessment_precedence(self):
        setup = dict(next(item for item in SEEDS if item['scenario_id'] == 'hammer-bench'))
        setup['hammer'] = dict(setup['hammer'], eta='3/4', K0='3/2', rho='.5')
        self.cli('init')
        self.cli('seed', '--file', '-', payload=setup)
        key = setup['scenario_id']
        result = self.action('hammer', 'hit', self.event(key, Eset='5/2', W='1/8', source_id='fraction'))['result']
        self.assertEqual([result[name] for name in ('Ein', 'B', 'Er', 'unused')], ['15/8', '3/8', '1/8', '1/8'])
        self.assertTrue(result['balanced'])
        self.assertEqual(self.show(key, 'hammer')['energy']['f1']['Er'], '1/8')

        key = 'joint-cumulative'
        self.seed(key)
        def assess():
            return self.cli('joint', 'assess', '--scenario', key)['reason']
        def reading(version, name, predecessor, load, settlement, code=0):
            return self.action('joint', 'sample', self.event(key, version, rid=name, fact=name,
                               reading_id=name, sample_minute=0, F=0, generation=1,
                               Ptest=load, s=settlement, previous_id=predecessor), code)
        self.assertEqual(assess(), 'NO_SAMPLE')
        reading(0, 'pass', None, 6, 1)
        self.assertEqual(assess(), 'QUALIFIED')
        self.assertEqual(reading(1, 'bad-link', None, 6, 1, 2)['reason'], 'SAMPLE_PREDECESSOR')
        reading(1, 'fail', 'pass', 5, 2)
        self.assertEqual(assess(), 'TEST_LOAD_LOW')
        data = self.show(key, 'joint')
        self.assertEqual(data['candidates']['0']['id'], 'fail')

    def test_request_fact_version_and_validators(self):
        key = 'cross-10'
        self.seed(key)
        event = self.event(key, Eset='12.00')
        first = self.action('drive', 'hit', event)
        self.assertEqual(first, self.action('drive', 'hit', dict(event, Eset='24/2')))
        self.assertEqual(first, self.action('drive', 'hit', dict(event, request_id='alias', expected_version=90)))
        for changed, reason in ((dict(event, Eset=13), 'REQUEST_CONFLICT'),
                                (dict(event, Eset=13, request_id='alias2'), 'FACT_CONFLICT'),
                                (dict(event, fact_id='new', request_id='new'), 'VERSION_CONFLICT')):
            self.assertEqual(self.action('drive', 'hit', changed, 3)['reason'], reason)
        for value in (True, 1.5, '1/0', '1/1000001', '1000000001', 0):
            self.action('drive', 'hit', dict(event, Eset=value), 3)
        self.action('drive', 'hit', dict(event, B=99), 3)
        second = self.action('drive', 'hit', self.event(key, 1, rid='r2', fact='f2', Eset=12))
        self.assertEqual(second['minute'], first['minute'])
        self.assertGreater(second['sequence'], first['sequence'])

    def test_rollback_after_first_write_and_original_key_retry(self):
        key = 'cross-10'
        self.seed(key)
        written = []
        def interrupt(table):
            written.append(table)
            raise sqlite3.OperationalError('injected interruption')
        event = self.event(key, Eset=12)
        with Store(self.db, fault=interrupt) as store, self.assertRaises(sqlite3.OperationalError):
            store.submit('drive.hit', event)
        self.assertEqual(written, ['energy'])
        with sqlite3.connect(self.db) as db:
            for table in ('energy', 'penetrations', 'segments', 'impacts', 'requests', 'events'):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)
        initial = self.show(key)
        self.assertEqual((initial['pads']['pad-1']['w'], initial['soil_state']['current']['z'], initial['pile']['current']['F']), (0, 0, 0))
        result = self.action('drive', 'hit', event)
        self.assertEqual(result['version'], 1)
        self.assertEqual(result, self.action('drive', 'hit', event))
        self.assertEqual(len(self.show(key)['impacts']), 1)

    def test_two_connections_compete(self):
        key = 'cross-10'
        self.seed(key)
        barrier = Barrier(2)
        def hit(number):
            with Store(self.db) as store:
                barrier.wait(timeout=5)
                try:
                    return store.submit('drive.hit', self.event(key, rid=str(number), fact=str(number), Eset=12))[0]
                except Invalid as error:
                    return str(error)
        with ThreadPoolExecutor(2) as executor:
            result = list(executor.map(hit, (1, 2)))
        self.assertCountEqual(result, [0, 'VERSION_CONFLICT'])
        self.assertEqual(len(self.show(key)['energy']), 1)

    def test_audit_detects_projection_difference_and_demo_replays(self):
        first = self.cli('demo', '--case', 'all')
        with sqlite3.connect(self.db) as db:
            count = db.execute('SELECT count(*) FROM events').fetchone()[0]
        self.assertEqual(first, self.cli('demo', '--case', 'all'))
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM events').fetchone()[0], count)
        self.assertEqual(self.cli('audit', '--scenario', 'cross-10')['status'], 'OK')
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE layer_state SET data=? WHERE scenario_id=? AND entity_id=?",
                       ('{"a":"900"}', 'cross-10', 'base'))
        difference = self.cli('audit', '--scenario', 'cross-10', code=2)['difference']
        self.assertEqual((difference['table'], difference['key']), ('layer_state', 'base'))
