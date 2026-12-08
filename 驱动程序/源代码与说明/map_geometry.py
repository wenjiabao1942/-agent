"""Display-only coordinate adaptation. Original source coordinates are never written."""
import math


def wgs_to_gcj(lon: float, lat: float) -> tuple[float, float]:
    if not (72.004 <= lon <= 137.8347 and .8293 <= lat <= 55.8271):
        return lon, lat
    x, y = lon - 105, lat - 35
    dlat = -100 + 2*x + 3*y + .2*y*y + .1*x*y + .2*math.sqrt(abs(x))
    dlon = 300 + x + 2*y + .1*x*x + .1*x*y + .1*math.sqrt(abs(x))
    common = (20*math.sin(6*x*math.pi)+20*math.sin(2*x*math.pi))*2/3
    dlat += common + (20*math.sin(y*math.pi)+40*math.sin(y/3*math.pi))*2/3
    dlat += (160*math.sin(y/12*math.pi)+320*math.sin(y*math.pi/30))*2/3
    dlon += common + (20*math.sin(x*math.pi)+40*math.sin(x/3*math.pi))*2/3
    dlon += (150*math.sin(x/12*math.pi)+300*math.sin(x/30*math.pi))*2/3
    rad = lat/180*math.pi
    magic = 1-.006693421622965943*math.sin(rad)**2
    dlat = dlat*180 / ((6378245*(1-.006693421622965943)/(magic*math.sqrt(magic)))*math.pi)
    dlon = dlon*180 / ((6378245/math.sqrt(magic)*math.cos(rad))*math.pi)
    return lon+dlon, lat+dlat


def gcj_to_wgs(lon: float, lat: float) -> tuple[float, float]:
    # Iterative inverse of the common display approximation, not survey-grade positioning.
    x, y = lon, lat
    for _ in range(8):
        gx, gy = wgs_to_gcj(x, y)
        dx, dy = gx-lon, gy-lat
        x, y = x-dx, y-dy
        if max(abs(dx),abs(dy)) < 1e-8:
            break
    return x, y


def display_geometry(polyline, coordinate_system):
    if coordinate_system not in ('WGS84','EPSG:4326','GCJ-02'):
        return None
    try:
        points = [[float(v) for v in pair.split(',')] for pair in (polyline or '').split(';')]
        if len(points)<2 or any(len(p)!=2 or not all(math.isfinite(v) for v in p) or not(-180<=p[0]<=180 and -90<=p[1]<=90) for p in points):
            return None
        if coordinate_system == 'GCJ-02':
            points = [list(gcj_to_wgs(*p)) for p in points]
        return {'type':'LineString','coordinates':points}
    except (ValueError,TypeError):
        return None
