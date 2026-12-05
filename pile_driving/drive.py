from copy import deepcopy
from itertools import count
from fractions import Fraction
from . import hammer, soil, joint
from .model import Blocked, Invalid, fields, identifier, minute, number

_probe_seq = count()

UNITS = dict(depth='mm', compression='mm', penetration='mm', energy='J', resistance='N',
             stiffness='J/mm', time='min', stress='MPa', damage='teaching MPa-equivalent',
             load='N', settlement='mm', q='N/mm', recovery_rate='N/min', stress_factor='MPa/J')

COMMANDS = {
    'hammer.hit': 'Eset W source_id', 'hammer.replace': 'generation new_id',
    'soil.advance': 'B source_id', 'soil.retry': 'B source_id generation',
    'soil.wait': 'generation from_minute', 'joint.impact': 'B Er source_id',
    'joint.replace': 'generation new_id inspection',
    'joint.sample': 'reading_id sample_minute F generation Ptest s previous_id',
    'drive.hit': 'Eset', 'drive.retry': 'Eset generation',
    'drive.open': 'batch_id orders',
}

POOL_SELECTION_RULE = 'most_worn_first'


def seed(raw):
    if not isinstance(raw, dict) or raw.get('mode') not in ('hammer', 'soil', 'joint', 'drive'):
        raise Invalid('INVALID_MODE')
    mode = raw['mode']
    pool = 'pad_pool' in raw
    if pool and mode != 'drive':
        raise Invalid('POOL_MODE')
    names = 'scenario_id mode source_id minute'
    if mode in ('hammer', 'drive'):
        names += ' hammer'
        if pool:
            names += ' pad_pool'
        else:
            names += ' pad_id'
    if mode in ('soil', 'drive'):
        names += ' soil layers z'
    if mode in ('joint', 'drive'):
        names += ' joint joint_id pile_id'
    if mode == 'joint' and ('layers' in raw or 'z' in raw):
        names += ' layers z'
    fields(raw, names)
    result = dict(mode=mode, minute=minute(raw['minute']))
    for key in ('scenario_id', 'source_id', 'pad_id', 'joint_id', 'pile_id'):
        if key in raw:
            result[key] = identifier(raw[key])
    for name, module in (('hammer', hammer), ('soil', soil), ('joint', joint)):
        if name in raw:
            result[name] = module.configuration(raw[name])
    if pool:
        result['pad_pool'] = _pool_config(raw['pad_pool'], result['hammer']['L'])
    if 'layers' in raw:
        result['layers'] = soil.profile(raw['layers'])
        result['z'] = number(raw['z'], high=result['layers'][-1]['bottom'], integer=True)
    return result


def _pool_config(raw, life):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 3:
        raise Invalid('POOL_SIZE')
    result, ids = [], set()
    for row in raw:
        fields(row, 'pad_id w')
        pad_id = identifier(row['pad_id'])
        if pad_id in ids:
            raise Invalid('POOL_PAD_DUPLICATE')
        ids.add(pad_id)
        w = number(row['w'], integer=True)
        if not 0 <= w < Fraction(life):
            raise Invalid('POOL_PAD_WORN')
        result.append(dict(pad_id=pad_id, w=w))
    return result


def initialize(state, setup):
    for name in ('hammer', 'soil', 'joint'):
        if name in setup:
            state.put(name+'_config', 'config', setup[name])
    for layer in setup.get('layers', []):
        state.put('layers', layer['id'], layer)
        if 'soil' in setup:
            state.put('layer_state', layer['id'], {'a': 0})
    if 'soil' in setup:
        depth, end = setup['z'], setup['layers'][-1]['bottom']
        state.put('soil_state', 'current', dict(z=depth, D=end, c=0, generation=0, rest=0,
                                                hold_minute=None, status='END' if depth == end else 'RUN'))
    if 'hammer' in setup and 'pad_pool' not in setup:
        state.put('pads', setup['pad_id'], dict(id=setup['pad_id'], config_id=setup['hammer']['id'],
                                               generation=1, w=0, status='READY'))
    if 'pad_pool' in setup:
        for row in setup['pad_pool']:
            state.put('pads', row['pad_id'], dict(id=row['pad_id'], config_id=setup['hammer']['id'],
                                                  generation=1, w=row['w'], status='READY'))
        state.put('pool_state', 'current', dict(status='IDLE', batch_id=None))
    if 'joint' in setup:
        state.put('joints', setup['joint_id'], dict(id=setup['joint_id'], config_id=setup['joint']['id'],
                                                   generation=1, d=0, status='HEALTHY', reasons=[]))
        state.put('pile', 'current', dict(id=setup['pile_id'], F=0, initial_z=setup.get('z', 0)))


def normalize(command, raw):
    if command == 'drive.open':
        fields(raw, 'scenario_id request_id expected_version minute fact_id batch_id orders')
        result = {key: raw[key] for key in
                  ('scenario_id', 'request_id', 'expected_version', 'minute', 'fact_id', 'batch_id')}
        result['minute'] = minute(result['minute'])
        result['expected_version'] = number(result['expected_version'], integer=True)
        result['batch_id'] = identifier(result['batch_id'])
        result['orders'] = _normalize_orders(raw['orders'])
        return result
    if command == 'drive.hit' and 'order_id' in raw:
        fields(raw, 'scenario_id request_id expected_version minute fact_id batch_id order_id')
        result = dict(raw)
        result['minute'] = minute(result['minute'])
        result['expected_version'] = number(result['expected_version'], integer=True)
        result['batch_id'] = identifier(result['batch_id'])
        result['order_id'] = identifier(result['order_id'])
        return result
    fields(raw, 'scenario_id request_id expected_version minute fact_id ' + COMMANDS[command])
    result = dict(raw)
    for key, value in raw.items():
        if key in ('minute', 'from_minute', 'sample_minute'):
            result[key] = minute(value)
        elif key in ('generation', 'F', 'expected_version'):
            result[key] = number(value, integer=True)
        elif key in ('B', 'W', 'Er', 'Eset', 'Ptest', 's'):
            result[key] = number(value)
            if key == 'Eset' and result[key] == 0:
                raise Invalid('ENERGY_NOT_POSITIVE')
        elif key == 'inspection':
            fields(value, 'id source_id passed generation new_id')
            if type(value['passed']) is not bool:
                raise Invalid('INVALID_INSPECTION')
            result[key] = dict(id=identifier(value['id']), source_id=identifier(value['source_id']),
                               passed=value['passed'], generation=number(value['generation'], integer=True),
                               new_id=identifier(value['new_id']))
        elif key == 'orders':
            result[key] = _normalize_orders(value)
        elif key in ('batch_id', 'order_id') or (key != 'previous_id' or value is not None):
            result[key] = identifier(value)
    return result


def _normalize_orders(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 6:
        raise Invalid('POOL_ORDER_SIZE')
    orders, ids = [], set()
    for row in raw:
        fields(row, 'order_id Eset pmin smax')
        order_id = identifier(row['order_id'])
        if order_id in ids:
            raise Invalid('POOL_ORDER_DUPLICATE')
        ids.add(order_id)
        energy = number(row['Eset'])
        if energy <= 0:
            raise Invalid('ENERGY_NOT_POSITIVE')
        orders.append(dict(order_id=order_id, Eset=energy,
                           pmin=number(row['pmin'], integer=True), smax=number(row['smax'])))
    return orders


def execute(state, command, event):
    group, action = command.split('.')
    if group == 'drive' and action == 'open':
        return pool_open(state, event)
    pool = state.get('pool_state', 'current')
    if pool is not None:
        if group != 'drive' or action not in ('hit',) or 'order_id' not in event:
            raise Blocked('POOL_BATCH_LOCKED')
        return pool_hit(state, event)
    mode = state.mode
    if group != mode and not (mode == 'drive' and command in (
            'hammer.replace', 'soil.wait', 'joint.replace', 'joint.sample')):
        raise Invalid('MODE_MISMATCH')
    if group == 'drive':
        trial = action == 'retry'
        entry = hammer.budget(state, Fraction(event['Eset']))
        soil.ready(state, event, trial)
        joint.ready(state)
        penetration = soil.plan(state, entry['B'])
        energy = hammer.finish(state, event, entry, penetration['W'])
        soil.finish(state, event, penetration, trial)
        impact = joint.impact(state, event, entry['B'], energy['Er'])
        return dict(energy=energy, penetration=penetration, impact=impact)
    if command == 'hammer.hit':
        return hammer.finish(state, event, hammer.budget(state, Fraction(event['Eset'])), Fraction(event['W']))
    if command in ('soil.advance', 'soil.retry'):
        trial = action == 'retry'
        soil.ready(state, event, trial)
        return soil.finish(state, event, soil.plan(state, Fraction(event['B'])), trial)
    if command == 'joint.impact':
        return joint.impact(state, event, Fraction(event['B']), Fraction(event['Er']))
    handler = {'hammer.replace': hammer.replace, 'soil.wait': soil.wait,
               'joint.replace': joint.replace, 'joint.sample': joint.sample}[command]
    return handler(state, event)


# ---------------------------------------------------------------------------
# 锤垫周转台账
# ---------------------------------------------------------------------------

class _Ghost:
    """内存投影，按真实台账同构的方式完整结算一击，不落库。"""

    def __init__(self, state):
        from .storage import TABLES
        self.id = state.id
        self.mode = state.mode
        self.minute = state.minute
        self.version = state.version
        self.memory = {table: deepcopy(state.rows(table)) for table in TABLES}

    def put(self, table, key, value):
        self.memory[table][key] = deepcopy(value)
    def get(self, table, key):
        value = self.memory[table].get(key)
        return deepcopy(value) if value is not None else None

    def rows(self, table):
        return deepcopy(self.memory[table])

    def active(self, table):
        return next(row for row in self.memory[table].values() if row['status'] != 'RETIRED')


def _probe(event_minute, Eset):
    return dict(fact_id=f"probe:{next(_probe_seq)}", minute=event_minute, Eset=Fraction(Eset))


def _simulate_hit(ghost, pad_id, order, probe):
    pad = ghost.get('pads', pad_id)
    entry = hammer.budget(ghost, Fraction(order['Eset']), pad)
    soil.ready(ghost, probe, False)
    joint.ready(ghost)
    penetration = soil.plan(ghost, entry['B'])
    energy = hammer.finish(ghost, probe, entry, penetration['W'], ghost.get('pads', pad_id))
    soil.finish(ghost, probe, penetration, False)
    impact = joint.impact(ghost, probe, entry['B'], energy['Er'])
    return entry, penetration, impact


def _viable(ghost, pad_id, order, probe):
    pad = ghost.get('pads', pad_id)
    if pad['status'] != 'READY':
        return False
    snapshot = _snapshot(ghost)
    try:
        entry, penetration, impact = _simulate_hit(ghost, pad_id, order, probe)
    except Blocked:
        _restore(ghost, snapshot)
        return False
    ok = (penetration['penetration'] >= order['pmin']
          and impact['sigma'] <= order['smax']
          and ghost.get('soil_state', 'current')['status'] == 'RUN'
          and ghost.active('joints')['status'] == 'HEALTHY')
    _restore(ghost, snapshot)
    return ok


def _snapshot(ghost):
    return deepcopy(ghost.memory)


def _restore(ghost, memory):
    ghost.memory = memory


def _state_key(ghost, remaining):
    pads = ghost.rows('pads')
    ground = ghost.get('soil_state', 'current')
    pile_joint = ghost.active('joints')
    return (tuple(sorted((pid, row['w'], row['status']) for pid, row in pads.items())),
            ground['z'], ground['c'], ground['status'], ground['generation'],
            tuple(sorted((lid, row['a']) for lid, row in ghost.rows('layer_state').items())),
            pile_joint['id'], pile_joint['d'], pile_joint['status'],
            tuple(sorted(remaining)))


def _feasible(ghost, orders, minute, memo=None):
    """无论余单按何种先后叫号都能兑现，才返回 True。"""
    if memo is None:
        memo = {}
    if not orders:
        return True
    key = _state_key(ghost, {row['order_id'] for row in orders})
    if key in memo:
        return memo[key]
    for order in orders:
        rest = [row for row in orders if row['order_id'] != order['order_id']]
        some_choice_works = False
        for pad_id in sorted(ghost.rows('pads')):
            probe = _probe(minute, order['Eset'])
            if ghost.get('pads', pad_id)['status'] != 'READY':
                continue
            snapshot = _snapshot(ghost)
            if not _viable(ghost, pad_id, order, probe):
                continue
            _simulate_hit(ghost, pad_id, order, probe)
            if _feasible(ghost, rest, minute, memo):
                some_choice_works = True
            _restore(ghost, snapshot)
            if some_choice_works:
                break
        if not some_choice_works:
            memo[key] = False
            return False
    memo[key] = True
    return True


def _blockers(ghost, orders, minute):
    """开单拒绝时逐单说明：各垫本击为何不行，或会让哪张余单办不成。"""
    report = []
    for order in orders:
        rest = [row for row in orders if row['order_id'] != order['order_id']]
        rows = []
        for pad_id in sorted(ghost.rows('pads')):
            probe = _probe(minute, order['Eset'])
            snapshot = _snapshot(ghost)
            if not _viable(ghost, pad_id, order, probe):
                rows.append(dict(pad_id=pad_id, outcome='unusable_now'))
                _restore(ghost, snapshot)
                continue
            _simulate_hit(ghost, pad_id, order, probe)
            blocked = [row['order_id'] for row in rest
                       if not _feasible(ghost, [row], minute)]
            rows.append(dict(pad_id=pad_id,
                             outcome='blocks_remaining' if blocked else 'workable',
                             blocks=blocked))
            _restore(ghost, snapshot)
        report.append(dict(order_id=order['order_id'], pads=rows))
    return report


def _current_orders(state, pool):
    rows = state.rows('pool_orders')
    return [rows[key] for key in sorted(rows) if key.startswith(pool['batch_id'] + ':')]


def _as_orders(rows):
    return [dict(order_id=row['order_id'], Eset=Fraction(row['Eset']),
                 pmin=Fraction(row['pmin']), smax=Fraction(row['smax'])) for row in rows]


def pool_open(state, event):
    pool = state.get('pool_state', 'current')
    if pool is None:
        raise Blocked('POOL_NOT_ENABLED')
    if pool['status'] == 'OPEN':
        raise Blocked('POOL_BATCH_OPEN')
    if any(key.startswith(event['batch_id'] + ':')
           for key in state.rows('pool_orders')):
        raise Blocked('POOL_BATCH_ID_USED')
    orders = _as_orders(event['orders'])
    ghost = _Ghost(state)
    if not _feasible(ghost, orders, event['minute']):
        raise Blocked('POOL_BATCH_NOT_FEASIBLE',
                      details=dict(rule=POOL_SELECTION_RULE,
                                   blockers=_blockers(_Ghost(state), orders, event['minute'])))
    pool = dict(status='OPEN', batch_id=event['batch_id'])
    state.put('pool_state', 'current', pool)
    for order in orders:
        state.put('pool_orders', f"{event['batch_id']}:{order['order_id']}",
                  dict(order_id=order['order_id'], batch_id=event['batch_id'],
                       Eset=order['Eset'], pmin=order['pmin'], smax=order['smax'],
                       status='PENDING', fact_id=None, pad_id=None))
    return dict(pool=dict(pool), rule=POOL_SELECTION_RULE,
                accepted=[order['order_id'] for order in orders])


def _choose(candidates):
    """仍能兑现原承诺的垫中：磨耗最高优先（留住新垫的高能量本领取），同磨耗按编号。"""
    return sorted(candidates, key=lambda row: (-row['pad']['w'], row['pad_id']))[0]


def pool_hit(state, event):
    pool = state.get('pool_state', 'current')
    if pool['status'] != 'OPEN':
        raise Blocked('POOL_NO_OPEN_BATCH')
    key = f"{pool['batch_id']}:{event['order_id']}"
    stored = state.get('pool_orders', key)
    if stored is None:
        raise Blocked('POOL_ORDER_UNKNOWN')
    if stored['status'] != 'PENDING':
        raise Blocked('POOL_ORDER_DONE')
    order = _as_orders([stored])[0]
    ghost = _Ghost(state)
    remaining = _as_orders([row for row in _current_orders(state, pool) if row['status'] == 'PENDING'
                            and row['order_id'] != event['order_id']])
    candidates = []
    for pad_id in sorted(state.rows('pads')):
        if state.get('pads', pad_id)['status'] != 'READY':
            continue
        probe = _probe(event['minute'], order['Eset'])
        if not _viable(ghost, pad_id, order, probe):
            continue
        snapshot = _snapshot(ghost)
        _simulate_hit(ghost, pad_id, order, probe)
        if _feasible(ghost, remaining, event['minute']):
            candidates.append(dict(pad_id=pad_id, pad=state.get('pads', pad_id)))
        _restore(ghost, snapshot)
    if not candidates:
        raise Blocked('POOL_NO_PAD')
    choice = _choose(candidates)
    pad_id = choice['pad_id']
    pad = state.get('pads', pad_id)
    entry = hammer.budget(state, Fraction(order['Eset']), pad)
    soil.ready(state, event, False)
    joint.ready(state)
    penetration = soil.plan(state, entry['B'])
    energy = hammer.finish(state, event, entry, penetration['W'], pad)
    soil.finish(state, event, penetration, False)
    impact = joint.impact(state, event, entry['B'], energy['Er'])
    state.put('pool_ledger', event['fact_id'],
              dict(fact_id=event['fact_id'], batch_id=pool['batch_id'],
                   order_id=event['order_id'], pad_id=pad_id, minute=event['minute']))
    spent = state.get('pads', pad_id)['status'] == 'SPENT'
    stored.update(status='DONE', fact_id=event['fact_id'], pad_id=pad_id)
    state.put('pool_orders', key, stored)
    pending = [row for row in _current_orders(state, pool) if row['status'] == 'PENDING']
    if not pending:
        pool = dict(status='COMPLETE', batch_id=pool['batch_id'])
        state.put('pool_state', 'current', pool)
    inventory = [dict(pad_id=row['id'], w=row['w'], status=row['status'])
                 for row in sorted(state.rows('pads').values(), key=lambda row: row['id'])]
    selection = dict(order_id=event['order_id'], pad_id=pad_id,
                     rule=POOL_SELECTION_RULE, reason='most_worn_keeps_fresh_capacity',
                     alternatives=sorted(row['pad_id'] for row in candidates
                                         if row['pad_id'] != pad_id),
                     remaining=[row['order_id'] for row in pending],
                     pad_spent=spent,
                     inventory_after=inventory,
                     spare_capacity=_spare_capacity(state, _current_orders(state, pool)))
    return dict(energy=energy, penetration=penetration, impact=impact, selection=selection,
                pool=dict(pool))


def _spare_capacity(state, batch_orders):
    """用同一台仿真引擎实测每块可用垫眼下还能接本批哪一类工单，并附剩余寿命。"""
    life = state.get('hammer_config', 'config')['L']
    families = {}
    for row in batch_orders:
        families.setdefault((row['Eset'], row['pmin'], row['smax']), row['order_id'])
    ghost = _Ghost(state)
    ready_pads = sorted(pid for pid, row in state.rows('pads').items() if row['status'] == 'READY')
    serviceable = {}
    for spec, sample_id in families.items():
        order = dict(order_id=sample_id, Eset=Fraction(spec[0]),
                     pmin=Fraction(spec[1]), smax=Fraction(spec[2]))
        serviceable[sample_id] = [pid for pid in ready_pads
                                  if _viable(ghost, pid, order, _probe(ghost.minute, order['Eset']))]
    pads = [dict(pad_id=pid, w=state.get('pads', pid)['w'],
                 remaining_life=int(Fraction(life) - state.get('pads', pid)['w']))
            for pid in ready_pads]
    return dict(pads=pads, serviceable_now=serviceable)
