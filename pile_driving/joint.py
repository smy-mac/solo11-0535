from fractions import Fraction
from .model import Invalid, config, require
from .soil import layers


def configuration(raw):
    cfg = config(raw, 'alpha beta Ssoft Shard Dlimit Q smax', 'T', 'Dlimit Q T')
    if not (cfg['alpha'] or cfg['beta']) or cfg['Ssoft'] >= cfg['Shard']:
        raise Invalid('CONFIG_RANGE')
    return cfg


def ready(state):
    current = state.active('joints')
    require(current['status'] == 'HEALTHY', 'JOINT_LOCKED')
    return current


def advance_stamp(state):
    stamp = state.get('pile', 'current')
    stamp['F'] += 1
    state.put('pile', 'current', stamp)
    return stamp['F']


def impact(state, event, budget, rebound):
    current = ready(state)
    require(0 <= rebound <= budget, 'REBOUND_EXCEEDS_BUDGET')
    cfg = state.get('joint_config', 'config')
    stress = Fraction(cfg['alpha'])*budget + Fraction(cfg['beta'])*rebound
    before = Fraction(current['d'])
    damage = before + max(0, stress-Fraction(cfg['Ssoft']))
    reasons = []
    if stress > Fraction(cfg['Shard']):
        reasons.append('PEAK')
    if damage >= Fraction(cfg['Dlimit']):
        reasons.append('CUMULATIVE')
    current.update(d=damage, reasons=reasons, status='LOCKED' if reasons else 'HEALTHY')
    state.put('joints', current['id'], current)
    entry = dict(config_id=cfg['id'], joint_id=current['id'], generation=current['generation'],
                 B=budget, Er=rebound, sigma=stress, d_before=before, d=damage, reasons=reasons,
                 status=current['status'], F=advance_stamp(state), minute=event['minute'],
                 source_id=event.get('source_id'))
    state.put('impacts', event['fact_id'], entry)
    return entry


def replace(state, event):
    old = state.active('joints')
    require(old['generation'] == event['generation'], 'JOINT_GENERATION')
    require(old['status'] == 'LOCKED', 'JOINT_NOT_LOCKED')
    new_id = event['new_id']
    check = event['inspection']
    require(state.get('joints', new_id) is None, 'JOINT_ID_USED')
    require(state.get('inspections', check['id']) is None, 'INSPECTION_USED')
    require(check['passed'] and check['generation'] == old['generation'] and check['new_id'] == new_id,
            'INSPECTION_FAILED')
    old['status'] = 'RETIRED'
    state.put('joints', old['id'], old)
    new = dict(id=new_id, generation=old['generation']+1, d=0, status='HEALTHY', reasons=[],
               config_id=old['config_id'], inspection_id=check['id'])
    state.put('joints', new_id, new)
    state.put('inspections', check['id'], dict(check, old_id=old['id'], fact_id=event['fact_id']))
    return dict(new, F=advance_stamp(state))


def sample(state, event):
    pile = state.get('pile', 'current')
    active = state.active('joints')
    require(state.get('samples', event['reading_id']) is None, 'READING_ID_USED')
    require(event['sample_minute'] == event['minute'], 'SAMPLE_MINUTE')
    require(event['F'] == pile['F'], 'STALE_STAMP')
    require(event['generation'] == active['generation'], 'JOINT_GENERATION')
    previous = state.get('candidates', str(pile['F']))
    require(event['previous_id'] == (previous['id'] if previous else None), 'SAMPLE_PREDECESSOR')
    reading = {key: event[key] for key in ('reading_id', 'sample_minute', 'F', 'generation',
                                          'previous_id', 'Ptest', 's', 'fact_id')}
    reading.update(joint_id=active['id'], config_id=active['config_id'])
    state.put('samples', reading['reading_id'], reading)
    state.put('candidates', str(pile['F']), {'id': reading['reading_id']})
    return reading


def assess(state, at):
    pile = state.get('pile', 'current')
    current = state.active('joints')
    cfg = state.get('joint_config', 'config')
    ground = state.get('soil_state', 'current')
    z = ground['z'] if ground else pile['initial_z']
    capacity = sum((Fraction(layer['q']) * max(0, min(z, layer['bottom'])-layer['top'])
                    for layer in layers(state)), Fraction(0))
    candidate = state.get('candidates', str(pile['F']))
    reading = state.get('samples', candidate['id']) if candidate else None
    expiry = reading['sample_minute'] + cfg['T'] if reading else None
    checks = dict(JOINT_LOCKED=current['status'] != 'LOCKED', CAPACITY_LOW=capacity >= Fraction(cfg['Q']),
                  NO_SAMPLE=bool(state.rows('samples')), STALE_SAMPLE=reading is not None,
                  SAMPLE_EXPIRED=reading['sample_minute'] <= at < expiry if reading else None,
                  TEST_LOAD_LOW=Fraction(reading['Ptest']) >= Fraction(cfg['Q']) if reading else None,
                  SETTLEMENT_HIGH=Fraction(reading['s']) <= Fraction(cfg['smax']) if reading else None)
    reason = next((key for key, passed in checks.items() if not passed), 'QUALIFIED')
    return dict(status='QUALIFIED' if reason == 'QUALIFIED' else 'UNQUALIFIED', reason=reason,
                C=capacity, Q=cfg['Q'], z=z, at=at, evidence_id=reading['reading_id'] if reading else None,
                F=pile['F'], generation=current['generation'], joint_id=current['id'],
                sample_minute=reading['sample_minute'] if reading else None,
                expires_at=expiry, checks=checks)
