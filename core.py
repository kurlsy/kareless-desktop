"""Independent route planning, GPS interpolation and configurable traffic-light simulation.
GPL-3.0-or-later, Kareless contributors, 2026.
"""
from __future__ import annotations
import bisect
from dataclasses import dataclass, field
from datetime import datetime
import math
import random
import xml.etree.ElementTree as ET


def point(lat, lng):
    if type(lat) not in (int, float) or type(lng) not in (int, float):
        raise ValueError('Coordinates must be numbers')
    if not all(map(math.isfinite, (lat, lng))) or not -90 <= lat <= 90 or not -180 <= lng <= 180:
        raise ValueError('Coordinates outside valid latitude/longitude range')
    return {'lat': round(float(lat), 7), 'lng': round(float(lng), 7)}


def distance(a, b):
    a1, o1, a2, o2 = map(math.radians, (a['lat'], a['lng'], b['lat'], b['lng']))
    s = math.sin((a2-a1)/2)**2 + math.cos(a1)*math.cos(a2)*math.sin((o2-o1)/2)**2
    return 12742000 * math.asin(min(1, math.sqrt(s)))


def move(p, bearing_deg, meters):
    la, lo, b = math.radians(p['lat']), math.radians(p['lng']), math.radians(bearing_deg)
    angular = meters / 6371000
    la2 = math.asin(math.sin(la)*math.cos(angular)+math.cos(la)*math.sin(angular)*math.cos(b))
    lo2 = lo + math.atan2(math.sin(b)*math.sin(angular)*math.cos(la),math.cos(angular)-math.sin(la)*math.sin(la2))
    return point(math.degrees(la2), ((math.degrees(lo2)+180)%360)-180)


@dataclass
class Path:
    coords: list
    cumulative: list = field(init=False)
    length: float = field(init=False)

    def __post_init__(self):
        if not isinstance(self.coords, list) or not 2 <= len(self.coords) <= 25000:
            raise ValueError('Route must contain 2–25,000 coordinates')
        self.coords = [point(p['lat'],p['lng']) for p in self.coords]
        self.cumulative = [0.0]
        for a,b in zip(self.coords,self.coords[1:]):
            self.cumulative.append(self.cumulative[-1]+distance(a,b))
        self.length = self.cumulative[-1]
        if self.length < 1: raise ValueError('Route is too short')

    def at(self, meters):
        d = min(max(0,float(meters)),self.length)
        if d >= self.length: return self.coords[-1].copy()
        i = min(len(self.coords)-2,max(0,bisect.bisect_right(self.cumulative,d)-1))
        a,b = self.coords[i:i+2]
        seg = self.cumulative[i+1]-self.cumulative[i]
        fraction = (d-self.cumulative[i])/seg if seg else 0
        return point(a['lat']+(b['lat']-a['lat'])*fraction,
                     ((a['lng']+(((b['lng']-a['lng']+180)%360)-180)*fraction+180)%360)-180)


def traffic_settings(config):
    v = dict(config or {})
    mode = str(v.get('mode','off'))
    if mode not in ('off','fixed','random'): raise ValueError('Traffic mode must be off, fixed, or random')
    duration_mode = str(v.get('durationMode','fixed'))
    if duration_mode not in ('fixed','random'): raise ValueError('Stop duration mode invalid')
    def whole(key, default, lo, hi):
        n=v.get(key, default)
        if type(n) is not int or not lo <= n <= hi: raise ValueError(f'{key} must be {lo}–{hi}')
        return n
    out={'mode':mode, 'durationMode':duration_mode,
         'count':whole('count',4,0,120), 'minCount':whole('minCount',2,0,120),
         'maxCount':whole('maxCount',8,0,120), 'seconds':whole('seconds',20,1,600),
         'minSeconds':whole('minSeconds',8,1,600), 'maxSeconds':whole('maxSeconds',45,1,600)}
    if out['minCount']>out['maxCount'] or out['minSeconds']>out['maxSeconds']:
        raise ValueError('Random minimum cannot exceed maximum')
    return out


class Traffic:
    """Traffic lights distributed across *remaining* route. Live edits preserve passed lights.

    This is synthetic traffic light simulation, NOT an actual traffic signal database.
    """
    def __init__(self, length, config=None, rng=None):
        self.length=length
        self.rng=rng or random.Random()
        self.config=traffic_settings(config)
        self.anchors=[]
        self.triggered=0
        self.reconfigure(0,self.config)

    def reconfigure(self, progress, config):
        self.config=traffic_settings(config)
        c=self.config
        remaining=max(0,self.length-progress)
        if c['mode']=='off' or remaining<3: self.anchors=[]; return
        count = c['count'] if c['mode']=='fixed' else self.rng.randint(c['minCount'],c['maxCount'])
        # Avoid stacking stops within a few metres of one another on short routes.
        count=min(count,max(0,int(remaining//8)))
        self.anchors=sorted(progress+remaining*(i+self.rng.uniform(.25,.75))/(count+1)
                            for i in range(1,count+1))

    def next_at(self):
        return self.anchors[0] if self.anchors else None

    def consume(self):
        if not self.anchors: return None
        self.anchors.pop(0); self.triggered+=1
        c=self.config
        return c['seconds'] if c['durationMode']=='fixed' else self.rng.randint(c['minSeconds'],c['maxSeconds'])

    def duration(self):
        c=self.config
        return c['seconds'] if c['durationMode']=='fixed' else self.rng.randint(c['minSeconds'],c['maxSeconds'])


class _GpxTreeBuilder(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        # A parser callback sees declarations after XML encoding detection, so
        # UTF-16/BOM input cannot bypass a byte-string scan. Abort before the
        # internal subset can declare or expand entities. GPX needs no DTD.
        raise ValueError('GPX must not contain DTD or entity declarations')


def parse_gpx(raw):
    if len(raw)>5_000_000: raise ValueError('GPX must be under 5 MB')
    try: root=ET.fromstring(raw, parser=ET.XMLParser(target=_GpxTreeBuilder()))
    except ET.ParseError as e: raise ValueError('Invalid GPX file') from e
    pts=[]
    for node in root.iter():
        if node.tag.split('}')[-1] in ('trkpt','rtept'):
            pts.append(point(float(node.attrib['lat']),float(node.attrib['lon'])))
            if len(pts)>25000: raise ValueError('GPX file has too many points')
    return Path(pts).coords


def create_gpx(coords):
    import xml.sax.saxutils as sx
    items='\n'.join(f'<trkpt lat="{p["lat"]:.7f}" lon="{p["lng"]:.7f}" />' for p in coords)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<gpx xmlns="http://www.topografix.com/GPX/1/1" version="1.1" creator="Kareless">'
            '<trk><name>Kareless Route</name><trkseg>\n'+items+'\n</trkseg></trk></gpx>').encode()


def schedule_timing_validate(d):
    interval=d.get('repeat','once')
    if interval not in ('once','daily','weekdays','weekly'): raise ValueError('Invalid repeat setting')
    if interval=='once':
        try: when=datetime.fromisoformat(str(d.get('when','')))
        except ValueError as e: raise ValueError('Provide a local date and time') from e
        if when.tzinfo is not None: raise ValueError('Use a local date and time without a timezone suffix')
        if when <= datetime.now(): raise ValueError('One-time schedule must be in the future')
    else:
        import re
        if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',str(d.get('clock',''))):
            raise ValueError('Time must be HH:MM in your computer’s local time')
        if interval=='weekly' and type(d.get('weekday')) is not int: raise ValueError('Choose a weekday')
        if interval=='weekly' and not 0 <= d['weekday'] <= 6: raise ValueError('Invalid weekday')


def schedule_validate(d):
    action=d.get('action')
    if action not in ('set','route','restore'): raise ValueError('Schedule action must be set, route, or restore')
    schedule_timing_validate(d)
    if action=='set': point(d.get('lat'),d.get('lng'))
    if action=='route' and not isinstance(d.get('routeId'),str): raise ValueError('Select a saved route')
    return True


def schedule_occurrence(d, now):
    if not d.get('enabled',True): return None
    if d['repeat']=='once':
        when=datetime.fromisoformat(d['when'])
        return d['when'] if when<=now and (now-when).total_seconds()<75 else None
    if d['repeat']=='weekdays' and now.weekday()>4:return None
    if d['repeat']=='weekly' and now.weekday()!=d['weekday']:return None
    if now.strftime('%H:%M')!=d['clock']: return None
    return now.strftime('%Y-%m-%dT%H:%M')
