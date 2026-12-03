from fractions import Fraction
from .model import Invalid, config, number, require


def configuration(raw):
    result = config(raw, '', 'n_min N_stop Rmin', 'n_min Rmin')
    if result['N_stop'] < 2:
        raise Invalid('CONFIG_RANGE')
    return result


def profile(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 8:
        raise Invalid('PROFILE_SIZE')
    result = []
    for layer in raw:
        row = config(layer, 'R0 H g q', 'top bottom', 'R0')
        if not (row['top'] == (result[-1]['bottom'] if result else 0)
                and row['top'] < row['bottom'] <= 10000
                and row['id'] not in {item['id'] for item in result}):
            raise Invalid('PROFILE_GEOMETRY')
        result.append(row)
    return result


def layers(state):
    return sorted(state.rows('layers').values(), key=lambda row: row['top'])


def ready(state, event, trial):
    current = state.get('soil_state', 'current')
    require(current['status'] != 'END', 'PROFILE_END')
    if trial:
        require(current['status'] == 'HOLD', 'SOIL_NOT_HELD')
        require(current['generation'] == event['generation'], 'HOLD_GENERATION')
        require(current['rest'] >= state.get('soil_config', 'config')['Rmin'], 'REST_TOO_SHORT')
    else:
        require(current['status'] == 'RUN', 'SOIL_HELD')
    return current


def plan(state, budget):
    current = state.get('soil_state', 'current')
    start = position = current['z']
    remaining = budget
    segments = []
    for layer in layers(state):
        if position >= layer['bottom']:
            continue
        recovery = Fraction(state.get('layer_state', layer['id'])['a'])
        resistance = Fraction(layer['R0']) + recovery
        length = min(layer['bottom'] - position, (1000 * remaining) // resistance)
        if length == 0:
            break
        work = resistance * length / 1000
        segments.append(dict(layer_id=layer['id'], start=position, end=position+length, R=resistance, W=work))
        position += length
        remaining -= work
        if position < layer['bottom']:
            break
    return dict(start=start, end=position, penetration=position-start, W=budget-remaining, segments=segments)


def finish(state, event, entry, trial):
    current = state.get('soil_state', 'current')
    cfg = state.get('soil_config', 'config')
    current['z'] = entry['end']
    low = entry['penetration'] < cfg['n_min']
    if current['z'] == current['D']:
        current.update(status='END', c=0, rest=0)
    elif trial:
        if low:
            current.update(rest=0, hold_minute=event['minute'])
        else:
            current.update(status='RUN', c=0, rest=0)
    else:
        current['c'] = current['c'] + 1 if low else 0
        if current['c'] == cfg['N_stop']:
            current.update(status='HOLD', generation=current['generation']+1,
                           hold_minute=event['minute'], rest=0)
    for segment in entry['segments']:
        state.put('layer_state', segment['layer_id'], {'a': 0})
    state.put('soil_state', 'current', current)
    entry.update(config_id=cfg['id'], low=low, trial=trial, status=current['status'],
                 c=current['c'], generation=current['generation'], minute=event['minute'],
                 source_id=event.get('source_id'))
    state.put('penetrations', event['fact_id'], entry)
    for index, segment in enumerate(entry['segments']):
        state.put('segments', f"{event['fact_id']}:{index}", dict(segment, fact_id=event['fact_id']))
    return entry


def wait(state, event):
    current = state.get('soil_state', 'current')
    require(current['status'] == 'HOLD', 'SOIL_NOT_HELD')
    require(current['generation'] == event['generation'], 'HOLD_GENERATION')
    require(event['from_minute'] == state.minute and event['minute'] > state.minute, 'REST_INTERVAL')
    duration = event['minute'] - state.minute
    changes = {}
    for layer in layers(state):
        old = Fraction(state.get('layer_state', layer['id'])['a'])
        new = min(Fraction(layer['H']), old + Fraction(layer['g']) * duration)
        state.put('layer_state', layer['id'], {'a': new})
        changes[layer['id']] = dict(before=old, after=new)
    current['rest'] += duration
    state.put('soil_state', 'current', current)
    entry = dict(start=state.minute, end=event['minute'], duration=duration, changes=changes,
                 config_id=state.get('soil_config', 'config')['id'], generation=current['generation'],
                 rest=current['rest'])
    state.put('rests', event['fact_id'], entry)
    return entry
