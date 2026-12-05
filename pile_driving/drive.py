from fractions import Fraction
from itertools import permutations, product
import json

from . import hammer, soil, joint
from .model import Blocked, Invalid, encode, fields, identifier, minute, number

UNITS = dict(depth='mm', compression='mm', penetration='mm', energy='J', resistance='N',
             stiffness='J/mm', time='min', stress='MPa', damage='teaching MPa-equivalent',
             load='N', settlement='mm', q='N/mm', recovery_rate='N/min', stress_factor='MPa/J')

# Ledger tables that participate in a reconciliation replay.  `reconciliations`
# keeps the pending sheet itself and is deliberately excluded from each snapshot.
LEDGER_TABLES = ('hammer_config', 'pads', 'energy', 'soil_config', 'layers', 'layer_state',
                 'soil_state', 'penetrations', 'segments', 'rests', 'joint_config', 'joints',
                 'pile', 'impacts', 'inspections', 'samples', 'candidates')
TABLES = LEDGER_TABLES + ('reconciliations',)

COMMANDS = {
    'hammer.hit': 'Eset W source_id', 'hammer.replace': 'generation new_id',
    'soil.advance': 'B source_id', 'soil.retry': 'B source_id generation',
    'soil.wait': 'generation from_minute', 'joint.impact': 'B Er source_id',
    'joint.replace': 'generation new_id inspection',
    'joint.sample': 'reading_id sample_minute F generation Ptest s previous_id',
    'drive.hit': 'Eset', 'drive.retry': 'Eset generation',
    'drive.open': '', 'drive.witness': '', 'drive.seal': '',
}

RECONCILE = ('drive.open', 'drive.witness', 'drive.seal', 'drive.update')
MAX_SHEET_HITS = 8
POLICIES = ('entries', 'capacity')
SHEET_BASE = 'scenario_id request_id expected_version minute fact_id'


def seed(raw):
    if not isinstance(raw, dict) or raw.get('mode') not in ('hammer', 'soil', 'joint', 'drive'):
        raise Invalid('INVALID_MODE')
    mode = raw['mode']
    names = 'scenario_id mode source_id minute'
    if mode in ('hammer', 'drive'):
        names += ' hammer pad_id'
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
    if 'layers' in raw:
        result['layers'] = soil.profile(raw['layers'])
        result['z'] = number(raw['z'], high=result['layers'][-1]['bottom'], integer=True)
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
    if 'hammer' in setup:
        state.put('pads', setup['pad_id'], dict(id=setup['pad_id'], config_id=setup['hammer']['id'],
                                               generation=1, w=0, status='READY'))
    if 'joint' in setup:
        state.put('joints', setup['joint_id'], dict(id=setup['joint_id'], config_id=setup['joint']['id'],
                                                   generation=1, d=0, status='HEALTHY', reasons=[]))
        state.put('pile', 'current', dict(id=setup['pile_id'], F=0, initial_z=setup.get('z', 0)))


def normalize(command, raw):
    if command == 'drive.update':
        if not isinstance(raw, dict) or set(raw) != {'scenario_id', 'minute', 'Eset'}:
            raise Invalid('INVALID_FIELDS')
        energy = number(raw['Eset'])
        if energy == 0:
            raise Invalid('ENERGY_NOT_POSITIVE')
        return dict(scenario_id=identifier(raw['scenario_id']), request_id='forecast',
                    expected_version=0, minute=minute(raw['minute']), fact_id='forecast', Eset=energy)
    if command in RECONCILE:
        return normalize_sheet(command, raw)
    fields(raw, 'scenario_id request_id expected_version minute fact_id '+COMMANDS[command])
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
        elif key != 'previous_id' or value is not None:
            result[key] = identifier(value)
    return result


def normalize_sheet(command, raw):
    if not isinstance(raw, dict):
        raise Invalid('INVALID_FIELDS')
    base = SHEET_BASE.split()
    if command == 'drive.open':
        allowed = set(base) | {'hits', 'depth', 'policy'}
        if set(raw) - allowed or set(base) - set(raw):
            raise Invalid('INVALID_FIELDS')
        hits = raw['hits']
        if not isinstance(hits, list) or not 1 <= len(hits) <= MAX_SHEET_HITS:
            raise Invalid('SHEET_HITS')
        result = dict(scenario_id=identifier(raw['scenario_id']),
                      request_id=identifier(raw['request_id']),
                      expected_version=number(raw['expected_version'], integer=True),
                      minute=minute(raw['minute']), fact_id=identifier(raw['fact_id']))
        policy = raw.get('policy', 'capacity')
        if policy not in POLICIES:
            raise Invalid('SHEET_POLICY')
        result['policy'] = policy
        result['depth'] = None if raw.get('depth') is None else number(raw['depth'], high=10000, integer=True)
        result['hits'] = []
        earlier, seen = None, set()
        for hit in hits:
            if not isinstance(hit, dict):
                raise Invalid('INVALID_FIELDS')
            fields(hit, 'fact_id minute Eset')
            fact = identifier(hit['fact_id'])
            if fact in seen:
                raise Invalid('SHEET_HIT_USED')
            seen.add(fact)
            stamp = minute(hit['minute'])
            if earlier is not None and stamp < earlier:
                raise Invalid('SHEET_MINUTE_ORDER')
            earlier = stamp
            energy = number(hit['Eset'])
            if energy == 0:
                raise Invalid('ENERGY_NOT_POSITIVE')
            result['hits'].append(dict(fact_id=fact, minute=stamp, Eset=energy))
        return result
    if command == 'drive.witness':
        allowed = set(base) | {'hit_id', 'relation', 'other_id'}
        if set(raw) - allowed or set(base) - set(raw):
            raise Invalid('INVALID_FIELDS')
        return dict(scenario_id=identifier(raw['scenario_id']),
                    request_id=identifier(raw['request_id']),
                    expected_version=number(raw['expected_version'], integer=True),
                    minute=minute(raw['minute']), fact_id=identifier(raw['fact_id']),
                    hit_id=identifier(raw['hit_id']), relation=identifier(raw['relation']),
                    other_id=identifier(raw['other_id']))
    allowed = set(base) | {'depth'}
    if set(raw) - allowed or set(base) - set(raw):
        raise Invalid('INVALID_FIELDS')
    return dict(scenario_id=identifier(raw['scenario_id']), request_id=identifier(raw['request_id']),
                expected_version=number(raw['expected_version'], integer=True),
                minute=minute(raw['minute']), fact_id=identifier(raw['fact_id']),
                depth=None if raw.get('depth') is None else number(raw['depth'], high=10000, integer=True))


def physical_hit(state, event, trial):
    entry = hammer.budget(state, Fraction(event['Eset']))
    soil.ready(state, event, trial)
    joint.ready(state)
    penetration = soil.plan(state, entry['B'])
    energy = hammer.finish(state, event, entry, penetration['W'])
    soil.finish(state, event, penetration, trial)
    impact = joint.impact(state, event, entry['B'], energy['Er'])
    return dict(energy=energy, penetration=penetration, impact=impact)


def execute(state, command, event):
    group, action = command.split('.')
    mode = state.mode
    if command == 'drive.open':
        return open_sheet(state, event)
    if command == 'drive.witness':
        return add_witness(state, event)
    if command == 'drive.seal':
        return seal(state, event)
    if command == 'drive.update':
        return forecast_view(state, event)
    if group != mode and not (mode == 'drive' and command in (
            'hammer.replace', 'soil.wait', 'joint.replace', 'joint.sample')):
        raise Invalid('MODE_MISMATCH')
    if mode == 'drive':
        pending = state.get('reconciliations', 'pending')
        if pending:
            raise Blocked('RECONCILIATION_PENDING')
    if group == 'drive':
        if action in ('hit', 'retry') and event['fact_id'] in state.rows('energy'):
            raise Invalid('FACT_CONFLICT')
        return physical_hit(state, event, action == 'retry')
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


# --------------------------------------------------------------------------- reconciliation

def _record(value):
    return json.dumps(encode(value), ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _sheet_rows(state):
    return state.rows('reconciliations')


def _all(state, sheet, kind):
    return sorted((value for key, value in _sheet_rows(state).items() if key.startswith(f'{sheet}:{kind}:')),
                  key=lambda row: key_string(row))


def key_string(row):
    return row.get('fact_id') or row.get('id') or ''


def _hits(state, pending):
    return _all(state, pending['id'], 'hit')


def _witnesses(state, pending):
    return _all(state, pending['id'], 'witness')


def snapshot_of(state):
    return dict(minute=state.minute, version=state.version, sequence=state.sequence,
                tables={table: state.rows(table) for table in LEDGER_TABLES})


def restore_copy(setup, snapshot):
    from .storage import Projection
    local = Projection(setup)
    for table, rows in snapshot['tables'].items():
        for entity, value in rows.items():
            local.memory[table][entity] = _record(value)
    local.minute, local.version, local.sequence = snapshot['minute'], snapshot['version'], snapshot['sequence']
    return local


def hit_event(hit):
    return dict(minute=hit['minute'], fact_id=hit['fact_id'], Eset=hit['Eset'])


def run_chain(setup, snapshot, order):
    local = restore_copy(setup, snapshot)
    entries, executed = {}, []
    for hit in order:
        try:
            result = physical_hit(local, hit_event(hit), False)
        except Blocked as error:
            return dict(id='>'.join(item['fact_id'] for item in order), order=[item['fact_id'] for item in order],
                        complete=False, blocked=hit['fact_id'], reason=str(error),
                        depth=local.get('soil_state', 'current')['z'], entries=entries, executed=executed)
        entries[hit['fact_id']] = result
        executed.append(hit['fact_id'])
        local.advance(hit, 0)
    depth = local.get('soil_state', 'current')['z']
    return dict(id='>'.join(item['fact_id'] for item in order), order=[item['fact_id'] for item in order],
                complete=True, blocked=None, reason=None, depth=depth, entries=entries, executed=executed,
                damage=Fraction(local.active('joints')['d']))


def consistent_orders(hits, witnesses):
    groups = {}
    for hit in hits:
        groups.setdefault(hit['minute'], []).append(hit)
    blocks = [list(permutations(groups[stamp])) for stamp in sorted(groups)]
    orders = []
    for combination in product(*blocks):
        order = [hit for group in combination for hit in group]
        index = {hit['fact_id']: position for position, hit in enumerate(order)}
        keep = True
        for witness in witnesses:
            left, right = index.get(witness['hit_id']), index.get(witness['other_id'])
            if left is None or right is None:
                keep = False
            elif witness['relation'] == 'before' and left >= right:
                keep = False
            elif witness['relation'] == 'after' and left <= right:
                keep = False
            if not keep:
                break
        if keep:
            orders.append(order)
    return orders


def static_capacity(snapshot, depth):
    joint_cfg = snapshot['tables'].get('joint_config', {}).get('config', {})
    capacity = Fraction(0)
    for layer in sorted(snapshot['tables'].get('layers', {}).values(), key=lambda row: row['top']):
        capacity += Fraction(layer['q']) * max(0, min(int(depth), layer['bottom']) - layer['top'])
    return capacity, Fraction(joint_cfg.get('Q', 0))


def confirmed_entries(chains):
    if not chains:
        return []
    common = set(chains[0]['entries'])
    for chain in chains[1:]:
        common &= set(chain['entries'])
    facts = []
    for fact in sorted(common):
        first = _record(chains[0]['entries'][fact])
        if all(_record(chain['entries'][fact]) == first for chain in chains[1:]):
            facts.append(fact)
    return facts


def relations(chains):
    result = {}
    for chain in chains:
        index = {fact: position for position, fact in enumerate(chain['order'])}
        for left in index:
            for right in index:
                if left != right and index[left] < index[right]:
                    result.setdefault((left, right), set()).add(chain['id'])
    return {pair: True for pair, ids in result.items() if len(ids) == len(chains)}


def analyse(state, pending, depth, witnesses):
    hits = _hits(state, pending)
    orders = consistent_orders(hits, witnesses)
    snapshot = snapshot_of(state)
    setup = state.setup
    chains = [run_chain(setup, snapshot, order) for order in orders]
    complete = [chain for chain in chains if chain['complete']]
    matching = [chain for chain in complete if depth is None or chain['depth'] == depth]
    conflict = depth is not None and bool(complete) and not matching
    return dict(orders=orders, chains=chains, complete=complete, matching=matching, conflict=conflict,
                snapshot=snapshot, hits=hits, witnesses=witnesses, depth=depth)


def explanation_view(analysis):
    chains = sorted(analysis['matching'], key=lambda chain: chain['id'])
    capacity = {}
    for chain in chains:
        value, target = static_capacity(analysis['snapshot'], chain['depth'])
        capacity[chain['id']] = dict(C=value, Q=target, passes=value >= target)
    confirmed = confirmed_entries(chains)
    stamps = {hit['fact_id']: hit['minute'] for hit in analysis['hits']}
    markers = []
    for fact in confirmed:
        entry = chains[0]['entries'][fact]
        markers.append(dict(fact_id=fact, minute=stamps[fact], Eset=entry['energy']['Eset'],
                            penetration=entry['penetration']['end'],
                            damage=Fraction(entry['impact']['d']),
                            steps=dict(low=entry['penetration']['low'],
                                       soil_status=entry['penetration']['status'],
                                       pad_w=entry['energy']['w_before'] + 1,
                                       joint_status=entry['impact']['status'])))
    possible = sorted({chain['depth'] for chain in chains})
    return dict(
        explanations=[dict(order=list(chain['order']), depth=chain['depth'], capacity=capacity[chain['id']],
                           blocked=chain['blocked'], reason=chain['reason']) for chain in chains],
        possible_depths=possible,
        confirmed=markers,
        capacity_values=[dict(depth=chain['depth'], C=capacity[chain['id']]['C'],
                              Q=capacity[chain['id']]['Q'], passes=capacity[chain['id']]['passes'])
                         for chain in chains])


def question_view(state, pending, analysis, policy):
    hits = analysis['hits']
    base = analysis['matching']
    fixed = relations(base)
    stamps = sorted({hit['minute'] for hit in hits})
    candidates = []
    for stamp in stamps:
        group = sorted((hit for hit in hits if hit['minute'] == stamp), key=lambda hit: hit['fact_id'])
        for left_index in range(len(group)):
            for right_index in range(left_index + 1, len(group)):
                left, right = group[left_index]['fact_id'], group[right_index]['fact_id']
                if (left, right) in fixed or (right, left) in fixed:
                    continue
                branches = []
                for relation, hit_id, other_id in (('before', left, right), ('after', left, right)):
                    extra = dict(hit_id=hit_id, relation=relation, other_id=other_id)
                    branch = analyse(state, pending, analysis['depth'], analysis['witnesses'] + [extra])
                    view = explanation_view(branch)
                    if not branch['matching']:
                        branches = []
                        break
                    verdicts = {item['passes'] for item in view['capacity_values']}
                    branches.append(dict(relation=relation, hit_id=hit_id,
                                         possible_depths=view['possible_depths'],
                                         confirmed=len(view['confirmed']),
                                         capacity_reliable=len(verdicts) == 1,
                                         capacity_verdict=('PASS' if verdicts == {True} else
                                                           'LOW' if verdicts == {False} else 'MIXED'),
                                         C=sorted({str(item['C']) for item in view['capacity_values']})))
                if len(branches) != 2:
                    continue
                candidates.append(dict(
                    hit_id=left, other_id=right, minute=stamp,
                    ask=f'{left} 是否在 {right} 之前',
                    min_confirmed=min(branch['confirmed'] for branch in branches),
                    capacity_reliable=all(branch['capacity_reliable'] for branch in branches),
                    branches=branches))
    if policy == 'capacity':
        rank = lambda item: (not item['capacity_reliable'], -item['min_confirmed'], item['minute'],
                             item['hit_id'], item['other_id'])
    else:
        rank = lambda item: (-item['min_confirmed'], not item['capacity_reliable'], item['minute'],
                             item['hit_id'], item['other_id'])
    candidates.sort(key=rank)
    return candidates


def foreclosed_view(state, pending, analysis):
    opened = pending.get('opened', [])
    current = {chain['id'] for chain in analysis['complete']}
    return [order for order in opened if order not in current]


def pending_view(state):
    pending = state.get('reconciliations', 'pending')
    if not pending:
        return None
    hits = _hits(state, pending)
    return dict(id=pending['id'], opened_minute=pending['opened_minute'], policy=pending['policy'],
                depth=pending['depth'], facts=list(pending['facts']),
                minutes=sorted({hit['minute'] for hit in hits}),
                witnesses=[dict(id=item['id'], hit_id=item['hit_id'], relation=item['relation'],
                                other_id=item['other_id'], at=item['at'])
                           for item in _witnesses(state, pending)])


def open_sheet(state, event):
    if state.mode != 'drive':
        raise Invalid('MODE_MISMATCH')
    if state.get('reconciliations', 'pending'):
        raise Blocked('RECONCILIATION_PENDING')
    if event['minute'] < state.minute:
        raise Invalid('TIME_REVERSED')
    hits = [dict(hit) for hit in event['hits']]
    for hit in hits:
        if hit['minute'] < state.minute:
            raise Invalid('SHEET_MINUTE')
    clashes = set(state.rows('energy')) | set(state.rows('penetrations')) | set(state.rows('impacts'))
    for hit in hits:
        if hit['fact_id'] in clashes:
            raise Blocked('FACT_CONFLICT')
    sheet_id = event['fact_id']
    if sheet_id in _sheet_rows(state):
        raise Invalid('SHEET_ID_USED')
    pending = dict(id=sheet_id, opened_minute=event['minute'], policy=event['policy'],
                   depth=event['depth'], facts=[hit['fact_id'] for hit in hits], opened=[])
    for hit in hits:
        state.put('reconciliations', f'{sheet_id}:hit:{hit["fact_id"]}', hit)
    probe = analyse(state, pending, event['depth'], [])
    if event['depth'] is not None and not probe['matching']:
        raise Blocked('DEPTH_UNEXPLAINED')
    pending['opened'] = sorted(chain['id'] for chain in probe['complete'])
    state.put('reconciliations', 'pending', pending)
    view = explanation_view(probe)
    return dict(sheet_id=sheet_id, status='PENDING', depth=event['depth'],
                policy=event['policy'], possible_depths=view['possible_depths'],
                explanations=view['explanations'], confirmed=view['confirmed'],
                minutes=sorted({hit['minute'] for hit in hits}), facts=pending['facts'])


def add_witness(state, event):
    if state.mode != 'drive':
        raise Invalid('MODE_MISMATCH')
    pending = state.get('reconciliations', 'pending')
    if not pending:
        raise Blocked('NO_PENDING')
    if event['relation'] not in ('before', 'after'):
        raise Invalid('SHEET_RELATION')
    if event['hit_id'] == event['other_id'] or event['hit_id'] not in pending['facts'] \
            or event['other_id'] not in pending['facts']:
        raise Invalid('SHEET_HIT_UNKNOWN')
    if event['fact_id'] in {item['id'] for item in _all(state, pending['id'], 'witness')}:
        raise Invalid('SHEET_WITNESS_USED')
    hits = {hit['fact_id']: hit for hit in _hits(state, pending)}
    if hits[event['hit_id']]['minute'] != hits[event['other_id']]['minute']:
        raise Blocked('SHEET_WITNESS_MINUTE')
    witness = dict(id=event['fact_id'], hit_id=event['hit_id'], relation=event['relation'],
                   other_id=event['other_id'], at=event['minute'])
    trial = analyse(state, pending, pending['depth'], _witnesses(state, pending) + [witness])
    if not trial['matching']:
        if trial['complete'] and pending['depth'] is not None:
            raise Blocked('SHEET_DEPTH_CONFLICT')
        raise Blocked('SHEET_WITNESS_INVALID')
    state.put('reconciliations', f'{pending["id"]}:witness:{event["fact_id"]}', witness)
    view = explanation_view(trial)
    return dict(sheet_id=pending['id'], status='PENDING', possible_depths=view['possible_depths'],
                explanations=view['explanations'], confirmed=view['confirmed'],
                foreclosed=foreclosed_view(state, pending, trial))


def seal(state, event):
    pending = state.get('reconciliations', 'pending')
    if not pending:
        raise Blocked('NO_PENDING')
    if event['minute'] < pending['opened_minute']:
        raise Invalid('TIME_REVERSED')
    depth = pending['depth'] if pending['depth'] is not None else event.get('depth')
    if depth is None:
        raise Invalid('SHEET_DEPTH_REQUIRED')
    if event.get('depth') is not None and pending['depth'] is not None and event['depth'] != pending['depth']:
        raise Invalid('SHEET_DEPTH_CHANGED')
    if event.get('depth') is not None and pending['depth'] is None:
        trial = analyse(state, pending, event['depth'], _witnesses(state, pending))
        if not trial['matching']:
            raise Blocked('SHEET_DEPTH_CONFLICT')
        pending['depth'] = event['depth']
    witnesses = _witnesses(state, pending)
    analysis = analyse(state, pending, depth, witnesses)
    chains = sorted(analysis['matching'], key=lambda chain: chain['id'])
    if not chains:
        raise Blocked('SHEET_DEPTH_CONFLICT')
    facts = common_entries(chains)
    if not facts:
        raise Blocked('SHEET_AMBIGUOUS')
    chosen = chains[0]
    hits = {hit['fact_id']: hit for hit in _hits(state, pending)}
    state.put('reconciliations', 'pending', None)
    committed = []
    for fact in chosen['order']:
        result = physical_hit(state, hit_event(hits[fact]), False)
        committed.append(dict(fact_id=fact, minute=hits[fact]['minute'], Eset=hits[fact]['Eset'],
                              penetration=result['penetration']['end'],
                              damage=Fraction(result['impact']['d'])))
    for hit in _hits(state, pending):
        state.put('reconciliations', f'{pending["id"]}:hit:{hit["fact_id"]}', None)
    receipt = dict(status='SEALED', sheet_id=pending['id'], depth=depth,
                   sealed_minute=event['minute'], order=list(chosen['order']),
                   committed=committed, static_test='NOT_PERFORMED')
    state.put('reconciliations', f'{pending["id"]}:receipt', receipt)
    return receipt


def receipt_event(command, event, result):
    if command == 'drive.seal':
        return _record(result)
    return ''


def common_entries(chains):
    if not chains:
        return []
    common, reference = list(chains[0]['order']), chains[0]
    for fact in common:
        first = _record(reference['entries'][fact])
        if any(_record(chain['entries'][fact]) != first for chain in chains[1:]):
            return []
    return common


def reconcile_view(state, policy=None):
    pending = state.get('reconciliations', 'pending')
    if not pending:
        receipt = next((value for key, value in _sheet_rows(state).items() if key.endswith(':receipt')), None)
        return dict(status='NONE', receipt=None if receipt is None else encode(receipt),
                    static_test='NOT_PERFORMED')
    policy = policy or pending['policy']
    if policy not in POLICIES:
        raise Invalid('SHEET_POLICY')
    analysis = analyse(state, pending, pending['depth'], _witnesses(state, pending))
    view = explanation_view(analysis)
    questions = question_view(state, pending, analysis, policy)
    return dict(status='PENDING', header=pending_view(state), depth=pending['depth'],
                policy=policy, possible_depths=view['possible_depths'],
                explanations=view['explanations'], confirmed=view['confirmed'],
                questions=questions, recommended=questions[0] if questions else None,
                foreclosed=foreclosed_view(state, pending, analysis),
                static_test='NOT_PERFORMED')


def forecast_view(state, raw):
    stamp, energy = raw['minute'], raw['Eset']
    if stamp < state.minute:
        raise Invalid('TIME_REVERSED')
    pending = state.get('reconciliations', 'pending')
    snapshot = snapshot_of(state)
    hits = _hits(state, pending) if pending else []
    if pending:
        if stamp < max(hit['minute'] for hit in hits):
            raise Invalid('SHEET_MINUTE_ORDER')
        chains = sorted(analyse(state, pending, pending['depth'], _witnesses(state, pending))['matching'],
                        key=lambda chain: chain['id'])
    else:
        chains = [dict(id='ledger', order=[], depth=snapshot['tables']['soil_state']['current']['z'])]
    forecast = []
    for chain in chains:
        local = restore_copy(state.setup, snapshot)
        for fact in chain['order'] if pending else ():
            physical_hit(local, hit_event(next(hit for hit in hits if hit['fact_id'] == fact)), False)
        try:
            result = physical_hit(local, hit_event(dict(fact_id='forecast', minute=stamp, Eset=energy)), False)
        except Blocked as error:
            forecast.append(dict(explanation=chain['id'], order=list(chain['order']), blocked=str(error)))
            continue
        forecast.append(dict(explanation=chain['id'], order=list(chain['order']), blocked=None,
                             depth=local.get('soil_state', 'current')['z'],
                             penetration=result['penetration']['end'],
                             damage=Fraction(result['impact']['d'])))
    depths = sorted({item['depth'] for item in forecast if item['blocked'] is None})
    damage = [item['damage'] for item in forecast if item['blocked'] is None]
    return dict(status='PREDICTED', minute=stamp, Eset=energy, possible_depths=depths,
                damage_min=min(damage) if damage else None, damage_max=max(damage) if damage else None,
                explanations=forecast, static_test='NOT_PERFORMED')
