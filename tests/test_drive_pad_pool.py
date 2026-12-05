import json
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from pile_driving import drive, hammer
from pile_driving.storage import Store

ROOT = Path(__file__).resolve().parents[1]

HAMMER = dict(id='hc', eta=1, rho=1, K0=2, k=1, xmax=2, L=3)
SOIL = dict(id='sc', n_min=1, N_stop=3, Rmin=1)
JOINT = dict(id='jc', alpha=1, beta=1, Ssoft=0, Shard=100, Dlimit=100, Q=1, smax=1, T=1)
LAYER = dict(id='base', top=0, bottom=40, R0=1000, H=0, g=0, q=0)
ORDERS = [
    dict(order_id='A', Eset=10, pmin=4, smax=10),
    dict(order_id='B', Eset=10, pmin=4, smax=10),
    dict(order_id='C', Eset=4, pmin=0, smax=0),
]


def rig_seed(scenario='rig', pads=(('X', 0), ('Y', 1))):
    return dict(scenario_id=scenario, mode='drive', source_id='offline-rig', minute=0,
                hammer=dict(HAMMER), pad_pool=[dict(pad_id=pid, w=w) for pid, w in pads],
                soil=dict(SOIL), joint=dict(JOINT), joint_id='joint-1', pile_id='pile-1',
                layers=[dict(LAYER)], z=0)


def open_event(scenario, batch, orders, rid='open', fact='f-open', version=0):
    return dict(scenario_id=scenario, request_id=rid, expected_version=version, minute=0,
                fact_id=fact, batch_id=batch, orders=orders)


def hit_event(scenario, batch, order_id, rid, fact, version, minute=0):
    return dict(scenario_id=scenario, request_id=rid, expected_version=version, minute=minute,
                fact_id=fact, batch_id=batch, order_id=order_id)


class PadPool(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / 'rig.sqlite'

    def cli(self, *args, payload=None, code=0):
        result = subprocess.run([sys.executable or '/proc/self/exe', '-B', '-m', 'pile_driving',
                                 '--db', str(self.db), *args],
                                cwd=ROOT, text=True, input=None if payload is None else json.dumps(payload),
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        return json.loads(result.stdout)

    def seed(self, seed=None):
        with Store(self.db) as store:
            store.init()
            store.seed(seed or rig_seed())

    def submit(self, command, event):
        with Store(self.db) as store:
            return store.submit(command, event)

    def projection(self, scenario='rig'):
        with Store(self.db) as store:
            return store.query(scenario, 'drive')['projection']

    def open_batch(self, scenario, batch, orders, version=0, rid='open', fact='f-open'):
        return self.submit('drive.open', open_event(scenario, batch, orders, rid, fact, version))

    def drive_open_cli(self, payload, code=0):
        return self.cli('drive', 'open', '--file', '-', payload=payload, code=code)

    # ------------------------------------------------------------------
    # 开单核单
    # ------------------------------------------------------------------
    def test_open_accepts_abc_and_records_pending_orders(self):
        self.seed()
        code, response = self.open_batch('rig', 'b1', ORDERS)
        self.assertEqual((code, response['status']), (0, 'ACCEPTED'))
        self.assertEqual(response['result']['accepted'], ['A', 'B', 'C'])
        self.assertEqual(response['result']['rule'], 'most_worn_first')
        projection = self.projection()
        self.assertEqual(projection['pool_state']['current'],
                         dict(status='OPEN', batch_id='b1'))
        self.assertEqual([projection['pool_orders'][f'b1:{o}']['status'] for o in ('A', 'B', 'C')],
                         ['PENDING', 'PENDING', 'PENDING'])
        # 开单不消耗垫、不预写击次
        self.assertEqual({pid: (row['w'], row['status'])
                          for pid, row in projection['pads'].items()},
                         {'X': (0, 'READY'), 'Y': (1, 'READY')})
        self.assertEqual(projection['pool_ledger'], {})
        self.assertEqual(projection['soil_state']['current']['z'], 0)
        self.assertEqual(len(projection['energy']), 0)

    def test_open_rejects_four_orders_and_keeps_initial_state(self):
        self.seed()
        four = ORDERS + [dict(order_id='D', Eset=4, pmin=0, smax=0)]
        code, response = self.open_batch('rig', 'b1', four)
        self.assertEqual(code, 2)
        self.assertEqual(response['reason'], 'POOL_BATCH_NOT_FEASIBLE')
        blockers = {(row['order_id']): {item['pad_id']: item for item in row['pads']}
                    for row in response['details']['blockers']}
        # C、D 连续先叫时，C 用掉 X 后无垫可办 D
        self.assertEqual(blockers['C']['X']['outcome'], 'blocks_remaining')
        self.assertIn('D', blockers['C']['X']['blocks'])
        self.assertEqual(blockers['C']['Y']['outcome'], 'unusable_now')
        self.assertEqual(blockers['D']['X']['blocks'], ['C'])
        # 任何一张先叫都没有完整出路
        for order_id in ('A', 'B', 'C', 'D'):
            self.assertTrue(any(item['outcome'] != 'workable'
                                for item in blockers[order_id].values()))
        projection = self.projection()
        self.assertEqual(projection['pool_state']['current'],
                         dict(status='IDLE', batch_id=None))
        self.assertEqual(projection['pool_orders'], {})
        self.assertEqual(projection['pool_ledger'], {})
        self.assertEqual({pid: (row['w'], row['status'])
                          for pid, row in projection['pads'].items()},
                         {'X': (0, 'READY'), 'Y': (1, 'READY')})
        self.assertEqual(projection['soil_state']['current']['z'], 0)
        self.assertEqual(projection['joints']['joint-1']['d'], 0)

    def test_open_blocker_distinguishes_unusable_now_from_future_block(self):
        # C 先叫：X 本击可行但会堵死后续；Y 本击就不合格（预算 1 J 产生 1 MPa 应力）
        self.seed()
        code, response = self.open_batch('rig', 'b1', ORDERS + [
            dict(order_id='D', Eset=4, pmin=0, smax=0)])
        blockers = {row['order_id']: {item['pad_id']: item for item in row['pads']}
                    for row in response['details']['blockers']}
        self.assertEqual(blockers['A']['Y']['outcome'], 'workable')
        self.assertEqual(blockers['A']['X']['outcome'], 'blocks_remaining')
        self.assertIn('C', blockers['A']['X']['blocks'])

    def test_open_validation_bounds(self):
        from pile_driving.model import Invalid
        self.seed()
        base = open_event('rig', 'b1', ORDERS)
        seven = [dict(ORDERS[0], order_id=f'O{i}') for i in range(7)]
        for label, mutate, reason in (
                ('too_many', lambda e: e.update(orders=seven), 'POOL_ORDER_SIZE'),
                ('duplicate', lambda e: e.update(orders=[ORDERS[0], dict(ORDERS[0], order_id='A')]),
                 'POOL_ORDER_DUPLICATE'),
                ('zero_energy', lambda e: e.update(orders=[dict(ORDERS[2], Eset=0)]),
                 'ENERGY_NOT_POSITIVE')):
            event = json.loads(json.dumps(base))
            mutate(event)
            event['request_id'] = label
            event['fact_id'] = label
            with self.assertRaises(Invalid) as context:
                self.submit('drive.open', event)
            self.assertEqual(str(context.exception), reason, label)

    def test_seed_rejects_pool_outside_drive_mode_and_worn_pad(self):
        from pile_driving.model import Invalid
        bad_mode = rig_seed()
        bad_mode['mode'] = 'hammer'
        bad_mode['pad_id'] = 'pad-1'
        with Store(self.db) as store:
            store.init()
            with self.assertRaises(Invalid):
                store.seed(bad_mode)
        spent_seed = rig_seed('rig2', (('X', 3),))
        with Store(self.db) as store:
            with self.assertRaises(Invalid):
                store.seed(spent_seed)
        four_pads = rig_seed('rig3', (('P1', 0), ('P2', 0), ('P3', 0), ('P4', 0)))
        with Store(self.db) as store:
            with self.assertRaises(Invalid):
                store.seed(four_pads)

    # ------------------------------------------------------------------
    # 实击领垫
    # ------------------------------------------------------------------
    def test_a_first_forces_y_and_lands_at_four_mm(self):
        self.seed()
        self.open_batch('rig', 'b1', ORDERS)
        code, response = self.submit('drive.hit', hit_event('rig', 'b1', 'A', 'ra', 'fa', 1))
        self.assertEqual(code, 0)
        result = response['result']
        self.assertEqual(result['selection']['pad_id'], 'Y')
        self.assertEqual(result['selection']['alternatives'], [])
        self.assertEqual(result['penetration']['end'], 4)
        self.assertEqual(result['energy']['B'], '4')
        self.assertEqual(result['impact']['sigma'], '4')
        projection = self.projection()
        self.assertEqual((projection['pads']['Y']['w'], projection['pads']['Y']['status']), (2, 'READY'))
        self.assertEqual(projection['pads']['X']['w'], 0)
        self.assertEqual(projection['pool_orders']['b1:A']['status'], 'DONE')
        self.assertEqual(projection['pool_ledger']['fa']['pad_id'], 'Y')

    def test_c_first_forces_x_then_a_and_b_each_take_a_pad(self):
        self.seed()
        self.open_batch('rig', 'b1', ORDERS)
        code, c = self.submit('drive.hit', hit_event('rig', 'b1', 'C', 'rc', 'fc', 1))
        self.assertEqual(c['result']['selection']['pad_id'], 'X')
        self.assertEqual(c['result']['selection']['alternatives'], [])
        self.assertEqual((c['result']['penetration']['penetration'],
                          c['result']['impact']['sigma'], c['result']['energy']['B']), (0, '0', '0'))
        code, a = self.submit('drive.hit', hit_event('rig', 'b1', 'A', 'ra', 'fa', 2))
        # C 后两垫同磨耗 w=1，按编号 X 先；X 仍能兑现承诺
        self.assertEqual(a['result']['selection']['pad_id'], 'X')
        self.assertEqual(a['result']['selection']['alternatives'], ['Y'])
        code, b = self.submit('drive.hit', hit_event('rig', 'b1', 'B', 'rb', 'fb', 3))
        self.assertEqual(b['result']['selection']['pad_id'], 'Y')
        self.assertEqual(b['result']['pool']['status'], 'COMPLETE')
        projection = self.projection()
        self.assertEqual({pid: (row['w'], row['status'])
                          for pid, row in projection['pads'].items()},
                         {'X': (2, 'READY'), 'Y': (2, 'READY')})

    def test_zero_penetration_hit_still_consumes_one_life(self):
        self.seed()
        self.open_batch('rig', 'b1', [ORDERS[2]])
        code, response = self.submit('drive.hit', hit_event('rig', 'b1', 'C', 'rc', 'fc', 1))
        self.assertEqual(response['result']['penetration']['penetration'], 0)
        self.assertEqual(self.projection()['pads']['X']['w'], 1)

    def test_pad_reaching_life_stays_on_spent_ledger(self):
        # Y 已用一击，再承受两击即报废
        self.seed()
        self.open_batch('rig', 'b1', ORDERS)
        self.submit('drive.hit', hit_event('rig', 'b1', 'A', 'ra', 'fa', 1))
        code, c = self.submit('drive.hit', hit_event('rig', 'b1', 'C', 'rc', 'fc', 2))
        self.assertEqual(c['result']['selection']['pad_id'], 'Y')
        self.assertTrue(c['result']['selection']['pad_spent'])
        pad = self.projection()['pads']['Y']
        self.assertEqual((pad['w'], pad['status']), (3, 'SPENT'))

    def test_unknown_and_duplicate_order_calls_are_rejected(self):
        self.seed()
        self.open_batch('rig', 'b1', ORDERS)
        code, response = self.submit('drive.hit', hit_event('rig', 'b1', 'ZZZ', 'rz', 'fz', 1))
        self.assertEqual((code, response['reason']), (2, 'POOL_ORDER_UNKNOWN'))
        self.submit('drive.hit', hit_event('rig', 'b1', 'A', 'ra', 'fa', 1))
        code, response = self.submit('drive.hit', hit_event('rig', 'b1', 'A', 'ra2', 'fa2', 2))
        self.assertEqual((code, response['reason']), (2, 'POOL_ORDER_DONE'))
        # 被拒击次不改变库存
        self.assertEqual(self.projection()['pads']['Y']['w'], 2)

    def test_legacy_commands_blocked_while_batch_open(self):
        self.seed()
        self.open_batch('rig', 'b1', ORDERS)
        cases = (
            ('hammer.replace', dict(generation=1, new_id='Z')),
            ('soil.wait', dict(generation=1, from_minute=0, minute=1)),
            ('drive.retry', dict(Eset=10, generation=1)),
        )
        for index, (command, extra) in enumerate(cases):
            event = dict(scenario_id='rig', request_id=f'block{index}', expected_version=1,
                         minute=extra.pop('minute', 0), fact_id=f'block{index}', **extra)
            code, response = self.submit(command, event)
            self.assertEqual((code, response['reason']), (2, 'POOL_BATCH_LOCKED'), command)
        # 无 order_id 的旧式 drive.hit 同样被挡
        code, response = self.submit('drive.hit', dict(
            scenario_id='rig', request_id='legacy', expected_version=1, minute=0,
            fact_id='flegacy', Eset=10))
        self.assertEqual((code, response['reason']), (2, 'POOL_BATCH_LOCKED'))

    # ------------------------------------------------------------------
    # 重送、关库重开与审计
    # ------------------------------------------------------------------
    def test_resend_returns_same_receipt_and_charges_life_once(self):
        self.seed()
        self.open_batch('rig', 'b1', ORDERS)
        event = hit_event('rig', 'b1', 'A', 'ra', 'fa', 1)
        code, first = self.submit('drive.hit', event)
        # 关库再开，同请求重送
        code, again = self.submit('drive.hit', event)
        self.assertEqual(again, first)
        projection = self.projection()
        self.assertEqual(len(projection['pool_ledger']), 1)
        self.assertEqual(projection['pads']['Y']['w'], 2)
        self.assertEqual(len(projection['energy']), 1)
        # 随后 C 作为零贯入实击入账，B 仍可办成
        code, c = self.submit('drive.hit', hit_event('rig', 'b1', 'C', 'rc', 'fc', 2))
        self.assertEqual((c['result']['penetration']['penetration'],
                          c['result']['impact']['sigma']), (0, '0'))
        code, b = self.submit('drive.hit', hit_event('rig', 'b1', 'B', 'rb', 'fb', 3))
        self.assertEqual(code, 0)
        with Store(self.db) as store:
            self.assertEqual(store.audit('rig')['status'], 'OK')

    def test_audit_replay_reproduces_pool_ledger(self):
        self.seed()
        self.open_batch('rig', 'b1', ORDERS)
        for rid, fact, version, order_id in (('ra', 'fa', 1, 'A'), ('rc', 'fc', 2, 'C'),
                                              ('rb', 'fb', 3, 'B')):
            self.submit('drive.hit', hit_event('rig', 'b1', order_id, rid, fact, version))
        with Store(self.db) as store:
            audit = store.audit('rig')
        self.assertEqual(audit['status'], 'OK')
        historic = self.cli('drive', 'show', '--scenario', 'rig', '--sequence', '2')['projection']
        self.assertEqual(sorted(historic['pool_ledger']), ['fa'])
        self.assertEqual(historic['pool_orders']['b1:C']['status'], 'PENDING')

    # ------------------------------------------------------------------
    # 领垫决策与下一批正式开单核对
    # ------------------------------------------------------------------
    def run_acb(self):
        self.seed()
        self.open_batch('rig', 'b1', [ORDERS[0], ORDERS[2], ORDERS[1]])
        for rid, fact, version, order_id in (('ra', 'fa', 1, 'A'), ('rc', 'fc', 2, 'C'),
                                              ('rb', 'fb', 3, 'B')):
            code, response = self.submit('drive.hit',
                                         hit_event('rig', 'b1', order_id, rid, fact, version))
            self.assertEqual(code, 0)
            yield response['result']['selection']

    def test_most_worn_rule_keeps_fresh_pad_for_high_energy_work(self):
        selections = list(self.run_acb())
        # A 必须 Y；C 时 X、Y 皆可，按磨耗优先选 Y；B 只能 X
        self.assertEqual([row['pad_id'] for row in selections], ['Y', 'Y', 'X'])
        self.assertEqual(selections[1]['alternatives'], ['X'])
        spare = selections[-1]['spare_capacity']
        self.assertEqual(spare['pads'], [dict(pad_id='X', w=1, remaining_life=2)])
        # 交接口径：w=1 的 X 眼下能办 A 类、不能办 C 类
        self.assertEqual(spare['serviceable_now'], {'A': ['X'], 'C': []})
        projection = self.projection()
        self.assertEqual((projection['pads']['X']['w'], projection['pads']['Y']['status']),
                         (1, 'SPENT'))

    def test_next_batch_formal_open_matches_handover_claim(self):
        list(self.run_acb())
        # 两张 C 类零应力工单：X 在 w=1 时 4J 预算为 1J，应力非零，接不下
        code, response = self.open_batch(
            'rig', 'b2', [ORDERS[2], dict(ORDERS[2], order_id='C2')], version=4, rid='o2', fact='g2')
        self.assertEqual((code, response['reason']), (2, 'POOL_BATCH_NOT_FEASIBLE'))
        # 一张 A 类高能量工单：X 仍有 4J 预算，正好进 4mm，可以接
        code, response = self.open_batch(
            'rig', 'b3', [dict(ORDERS[0], order_id='A2')], version=4, rid='o3', fact='g3')
        self.assertEqual(code, 0)
        self.assertEqual(response['result']['accepted'], ['A2'])

    def test_alternative_path_leaves_two_worn_pads_for_zero_stress_work(self):
        # C、A、B 顺序：C 强制 X，之后两垫同磨耗按编号取 X，B 取 Y，终结两垫皆 w=2
        self.seed()
        self.open_batch('rig', 'b1', [ORDERS[0], ORDERS[1], ORDERS[2]])
        for rid, fact, version, order_id in (('rc', 'fc', 1, 'C'), ('ra', 'fa', 2, 'A'),
                                              ('rb', 'fb', 3, 'B')):
            self.submit('drive.hit', hit_event('rig', 'b1', order_id, rid, fact, version))
        projection = self.projection()
        self.assertEqual({pid: row['w'] for pid, row in projection['pads'].items()},
                         {'X': 2, 'Y': 2})
        # 下一批两张 C 类（w=2 时 4J 预算为 0，零应力成立）可接
        code, response = self.open_batch(
            'rig', 'b2', [ORDERS[2], dict(ORDERS[2], order_id='C2')], version=4, rid='o2', fact='g2')
        self.assertEqual(code, 0)
        # 同磨耗库存的独立台账：一张 A 类接不下（w=2 时 10J 预算仅 2J，进不了 4mm）
        self.seed(rig_seed('rig-worn', (('X', 2), ('Y', 2))))
        code, response = self.open_batch(
            'rig-worn', 'b3', [dict(ORDERS[0], order_id='A2')], rid='o3', fact='g3')
        self.assertEqual((code, response['reason']), (2, 'POOL_BATCH_NOT_FEASIBLE'))
        blockers = {item['pad_id']: item for item in response['details']['blockers'][0]['pads']}
        self.assertEqual([blockers['X']['outcome'], blockers['Y']['outcome']],
                         ['unusable_now', 'unusable_now'])

    # ------------------------------------------------------------------
    # 正式入口（CLI）与 show 查询
    # ------------------------------------------------------------------
    def test_cli_open_hit_and_show(self):
        self.seed()
        opened = self.drive_open_cli(open_event('rig', 'b1', ORDERS))
        self.assertEqual(opened['status'], 'ACCEPTED')
        hit = self.cli('drive', 'hit', '--file', '-',
                       payload=hit_event('rig', 'b1', 'A', 'ra', 'fa', 1))
        self.assertEqual(hit['result']['selection']['pad_id'], 'Y')
        shown = self.cli('drive', 'show', '--scenario', 'rig')['projection']
        self.assertEqual(sorted(shown['pool_orders']), ['b1:A', 'b1:B', 'b1:C'])
        self.assertEqual(shown['pool_ledger']['fa']['pad_id'], 'Y')
        self.assertEqual(shown['pool_orders']['b1:B']['status'], 'PENDING')
        self.assertEqual({pid: row['status'] for pid, row in shown['pads'].items()},
                         {'X': 'READY', 'Y': 'READY'})

    def test_budgets_follow_pre_hit_wear_table(self):
        # 磨耗 0/1/2 上：10J 预算 6/4/2，4J 预算 0/1/0
        from pile_driving import drive
        self.seed()
        with Store(self.db) as store:
            _, state = store.load('rig')
            ghost = drive._Ghost(state)
            expected = {0: (Fraction(6), Fraction(0)), 1: (Fraction(4), Fraction(1)),
                        2: (Fraction(2), Fraction(0))}
            for wear, (budget_10, budget_4) in expected.items():
                pad = ghost.get('pads', 'X')
                pad['w'] = wear
                ghost.put('pads', 'X', pad)
                for energy, want in ((10, budget_10), (4, budget_4)):
                    drive._probe(0, energy)
                    entry = hammer.budget(ghost, Fraction(energy), ghost.get('pads', 'X'))
                    self.assertEqual(entry['B'], want, (wear, energy))


if __name__ == '__main__':
    unittest.main()
