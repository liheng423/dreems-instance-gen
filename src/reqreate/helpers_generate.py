import json
import math
import matplotlib.pyplot as plt
import networkx as nx
import numpy as np
import os
import osmnx as ox
import pandas as pd
import pickle
import random

try:
    import ray
    RAY_AVAILABLE = True
except ImportError:
    RAY_AVAILABLE = False
    print("Warning: Ray not available. Using sequential processing.")
import re
import shapely
from shapely.geometry import Point
from scipy.stats import cauchy
from scipy.stats import expon
from scipy.stats import gamma
try:
    from scipy.stats import gilbrat
except ImportError:
    # gilbrat was removed in newer scipy versions, use lognorm as equivalent
    gilbrat = None
from scipy.stats import lognorm
from scipy.stats import norm
from scipy.stats import powerlaw
from scipy.stats import poisson
from scipy.stats import uniform
from scipy.stats import wald
from multiprocessing import cpu_count
import gc
from datetime import datetime

from REQreate.passenger_requests import eval_expression

from collections import defaultdict
from time import perf_counter

PROFILE = defaultdict(float)
COUNTS = defaultdict(int)


import numpy as np
from sklearn.neighbors import BallTree

EARTH_RADIUS_M = 6_371_009


class NearestNodeFinder:
    def __init__(self, nodes):
        """
        nodes: DataFrame with index=node_id and columns ['x','y']
               x=lon, y=lat
        """
        self.node_ids = nodes.index.to_numpy()

        self.nodes_rad = np.deg2rad(
            nodes[["y", "x"]].to_numpy()
        )

        self.tree = BallTree(
            self.nodes_rad,
            metric="haversine"
        )

    def nearest(self, x, y, return_dist=False):
        point = np.deg2rad([[y, x]])

        dist, pos = self.tree.query(point, k=1)

        node = int(self.node_ids[pos[0, 0]])
        distance = float(dist[0, 0] * EARTH_RADIUS_M)

        if return_dist:
            return node, distance

        return node

class profile_block:
    def __init__(self, name):
        self.name = name

    def __enter__(self):
        self.t0 = perf_counter()

    def __exit__(self, exc_type, exc_val, exc_tb):
        PROFILE[self.name] += perf_counter() - self.t0
        COUNTS[self.name] += 1


def print_profile():
    total = sum(PROFILE.values())

    print("\n=== PROFILE SUMMARY ===")
    print(f"{'Block':35s} {'Calls':>10s} {'Time(s)':>12s} {'%':>8s}")

    for name, t in sorted(PROFILE.items(), key=lambda x: x[1], reverse=True):
        pct = 100 * t / total if total else 0
        print(
            f"{name:35s} "
            f"{COUNTS[name]:10d} "
            f"{t:12.3f} "
            f"{pct:7.1f}"
        )

def sample_pdfunc(_rng, pdfunc, loc, scale, aux, rseed):

    rng = np.random.RandomState(seed=rseed)
    
    if pdfunc == 'cauchy':
        radius = cauchy.rvs(loc=loc, scale=scale, size=1,random_state=rng)

    if pdfunc == 'expon':
        radius = expon.rvs(loc=loc, scale=scale, size=1,random_state=rng)

    if pdfunc == 'gamma':
        mux = (loc + scale) / 2
        a_scale = mux / aux
        radius = gamma.rvs(a=aux, scale=a_scale, size=1,random_state=rng)

    if pdfunc == 'gilbrat':
        radius = gilbrat.rvs(loc=loc, scale=scale, size=1,random_state=rng)

    if pdfunc == 'lognorm':
        radius = lognorm.rvs(loc=loc, scale=scale, size=1,random_state=rng)

    if pdfunc == 'normal':
        radius = norm.rvs(loc=loc, scale=scale, size=1,random_state=rng)

    if pdfunc == 'powerlaw':
        radius = powerlaw.rvs(a=aux, loc=loc, scale=scale, size=1,random_state=rng)

    if pdfunc == 'uniform':
        radius = uniform.rvs(loc=loc, scale=scale, size=1,random_state=rng)

    if pdfunc == 'wald':
        radius = wald.rvs(loc=loc, scale=scale, size=1,random_state=rng)
    
    if pdfunc == 'poisson':
        radius = poisson.rvs(a=aux, size=1,random_state=rng)

    return radius


def generate_req(GA, network, sorted_attributes, parameters, reqid, method_poi, distancex, pu, do, pdfunc, loc, scale, aux, time_stamps, replicate_num, reaction_times, num_requests, zonescsv,walk_finder,drive_finder):
    
    attributes = {}
    feasible_data = False
    first_time = True
    # Removed debug print: print(reqid)
    loc_attempts = 0
    att_attempts = 0
    while not feasible_data:
        
        attributes = {}
        feasible_data = True
        if method_poi:
            heads_or_tails = random.randint(0,1)
            if heads_or_tails == 1:
                
                for sa in range(len(sorted_attributes)):
                    if sorted_attributes[sa] == pu:
                        sorted_attributes[sa] = do
                    else:
                        if sorted_attributes[sa] == do:
                            sorted_attributes[sa] = pu

        
        for att in sorted_attributes:

            not_feasible_attribute = True
            exhaustion_iterations = 0

            while (not_feasible_attribute) and (exhaustion_iterations < 100):

                seed_attribute = ((reqid+1)*111*(replicate_num+1))+att_attempts+num_requests
                att_attempts += 1
                if GA.nodes[att]['type'] == 'location':

                    seed_location = ((reqid+1)*1111*(replicate_num+1))+loc_attempts+num_requests
                    random_zone_id = -1

                    if 'subset_zones' in GA.nodes[att]:

                        zone = GA.nodes[att]['subset_zones']

                        if zone is False:

                            if method_poi:

                                type_coord = att
                                #print(type_coord)
                                zones = network.zones.index.tolist()
                                
                                if heads_or_tails == 0:

                                    if type_coord == do:
                                        
                                        if not first_time:
                                            random.seed(seed_location)
                                            rseed = np.random.uniform(0,1)
                                            rseed = rseed * 1000
                                            #print(rseed)
                                            rseed = int(rseed)

                                            radius=sample_pdfunc(None, pdfunc, loc, scale, aux, rseed)
                                            

                                        else:
                                            radius = distancex
                                            first_time = False
                                        
                                        att_start = pu
                                        try:
                                            lat = attributes[att_start+'y']
                                            lon = attributes[att_start+'x']
                                            with profile_block("get_random_coord_radius"):
                                                point = network._get_random_coord_radius(lat, lon, radius, network.polygon, seed_location)
                                        except KeyError:
                                            point = Point(-1, -1)

                                    elif type_coord == pu:
                                        
                                        probabilities = network.zones['density_pois'].tolist()
                                        random_zone_id = np.random.choice(a=zones, size=1, p=probabilities)

                                        random_zone_id = random_zone_id[0]
                                        polygon_zone = network.zones.loc[random_zone_id]['polygon']
                                        with profile_block("get_random_coord"):
                                            point = network._get_random_coord(polygon_zone, seed_location)
                                    
                                else:

                                    if type_coord == pu:
                                        
                                        if not first_time:
                                            random.seed(seed_location)
                                            rseed = np.random.uniform(0,1)
                                            rseed = rseed * 1000
                                            #print(rseed)
                                            rseed = int(rseed)

                                            radius=sample_pdfunc(None, pdfunc, loc, scale, aux, rseed)
                                        else:
                                            radius = distancex
                                            first_time = False

                                        att_start = do
                                        try:
                                            lat = attributes[att_start+'y']
                                            lon = attributes[att_start+'x']
                                            with profile_block("get_random_coord_radius"):
                                                point = network._get_random_coord_radius(lat, lon, radius, network.polygon, seed_location)
                                        except KeyError:
                                            point = Point(-1, -1)

                                    elif type_coord == do:
                                        
                                        probabilities = network.zones['density_pois'].tolist()
                                        random_zone_id = np.random.choice(a=zones, size=1, p=probabilities)

                                        random_zone_id = random_zone_id[0]
                                        polygon_zone = network.zones.loc[random_zone_id]['polygon']
                                        with profile_block("get_random_coord"):
                                            point = network._get_random_coord(polygon_zone, seed_location)

                            else:

                                if (att != 'destination') and (att != 'origin') and (parameters['set_geographic_dispersion']['value'] == True):
                                    raise ValueError('Location attributes must be named origin and destination when setting Geographic Dispersion')
                                    
                                if (att == 'destination') and (parameters['set_geographic_dispersion']['value'] == True):
                                    
                                    random.seed(seed_location)
                                    rseed = np.random.uniform(0,1)
                                    rseed = rseed * 1000
                                    rseed = int(rseed)
                                    uniform.random_state = np.random.RandomState(seed=rseed)

                                    if network.vehicle_speed is not None:

                                        if 'min_dtt' in parameters:

                                            loc1 = parameters['min_dtt']['value']*network.vehicle_speed

                                        else:
                                            raise ValueError('Parameter min_dtt must be specified for Geographic dispersion')

                                        if 'max_dtt' in parameters:

                                            scale1 = parameters['max_dtt']['value']*network.vehicle_speed - loc1

                                        else:
                                            raise ValueError('Parameter max_dtt must be specified for Geographic dispersion')

                                        print(loc1, scale1)
                                        radius = uniform.rvs(loc=loc1, scale=scale1, size=1)

                                    else:
                                        raise ValueError('Geographic dispersion is only supported with fixed speed values. Set with set_fixed_speed')

                                    
                                    with profile_block("get_random_coord_radius"):
                                        point = network._get_random_coord_radius(attributes['originy'], attributes['originx'], radius, network.polygon, seed_location)

                                else:
                                    if 'subset_locations' in GA.nodes[att]:

                                        loc = GA.nodes[att]['subset_locations']
                                        
                                        if 'weights' in GA.nodes[att]:

                                            if parameters[loc]['locs'] == 'schools':
                                                idxs = random.choices(parameters[loc]['list_ids'+str(replicate_num)], weights=GA.nodes[att]['weights'], k=1)
                                                point = (network.schools.loc[idxs[0], 'lat'], network.schools.loc[idxs[0], 'lon'])
                                            elif parameters[loc]['locs'] == 'hospitals':
                                                idxs = random.choices(parameters[loc]['list_ids'+str(replicate_num)], weights=GA.nodes[att]['weights'], k=1)
                                                point = (network.hospitals.loc[idxs[0], 'lat'], network.hospitals.loc[idxs[0], 'lon'])
                                            elif parameters[loc]['locs'] == 'random':
                                                idxs = random.choices(parameters[loc]['list'+str(replicate_num)], weights=GA.nodes[att]['weights'], k=1)
                                                point = (parameters[loc]['list_lat'+str(replicate_num)][idxs], parameters[loc]['list_lon'+str(replicate_num)][idxs])
                                                #point = (network.schools.loc[idxs[0], 'lat'], network.schools.loc[idxs[0], 'lon'])
                                            else:
                                                with profile_block("get_random_coord"):
                                                    point = network._get_random_coord(network.polygon, seed_location)
                                        else:

                                            if parameters[loc]['locs'] == 'schools':
                                                idxs = random.choice(parameters[loc]['list_ids'+str(replicate_num)])
                                                #idxs = np.random.randint(0, parameters[loc]['size'])
                                                point = (network.schools.loc[idxs, 'lat'], network.schools.loc[idxs, 'lon'])
                                            elif parameters[loc]['locs'] == 'hospitals':
                                                idxs = random.choice(parameters[loc]['list_ids'+str(replicate_num)])
                                                point = (network.hospitals.loc[idxs, 'lat'], network.hospitals.loc[idxs, 'lon'])
                                            elif parameters[loc]['locs'] == 'random':
                                                #idxs = random.choice(parameters[loc]['list'+str(replicate_num)])
                                                idxs = np.random.randint(0, parameters[loc]['size'])
                                                #print("heerexx ", idxs)
                                                #idxs = int(idxs)
                                                point = (parameters[loc]['list_lat'+str(replicate_num)][idxs], parameters[loc]['list_lon'+str(replicate_num)][idxs])
                                                #print("heere ", point)

                                            else:
                                                with profile_block("get_random_coord"):
                                                    point = network._get_random_coord(network.polygon, seed_location)
                                    else:
                                        with profile_block("get_random_coord"):
                                            point = network._get_random_coord(network.polygon, seed_location) 
                            
                            try: 
                                point = (point.y, point.x)

                            except AttributeError:
                                pass

                        else:

                            zones = parameters[zone]['zones'+str(replicate_num)]

                            if 'weights' in GA.nodes[att]:

                                random_zone_id = random.choices(zones, weights=GA.nodes[att]['weights'], k=1)
                                random_zone_id = random_zone_id[0]
                                polygon_zone = network.zones.loc[random_zone_id]['polygon']

                            else:

                                random_zone_id = random.choice(zones)
                                polygon_zone = network.zones.loc[random_zone_id]['polygon']
                            
                            try:

                                if math.isnan(polygon_zone):
                                    R = network.zones.loc[random_zone_id]['radius']
                                    clat = network.zones.loc[random_zone_id]['center_y']
                                    clon = network.zones.loc[random_zone_id]['center_x']
                                    with profile_block("get_random_coord_circle"):
                                        point = network._get_random_coord_circle(R, clat, clon, seed_location)
                                    
                            except TypeError:
                            
                                with profile_block("get_random_coord"):
                                    point = network._get_random_coord(polygon_zone, seed_location)                                

                            point = (point.y, point.x)
                    else:

                        if 'subset_locations' in GA.nodes[att]:

                            loc = GA.nodes[att]['subset_locations']
                            
                            if 'weights' in GA.nodes[att]:

                                if parameters[loc]['locs'] == 'schools':
                                    idxs = random.choices(parameters[loc]['list_ids'+str(replicate_num)], weights=GA.nodes[att]['weights'], k=1)
                                    point = (network.schools.loc[idxs[0], 'lat'], network.schools.loc[idxs[0], 'lon'])
                                elif parameters[loc]['locs'] == 'random':
                                    idxs = random.choices(parameters[loc]['list'+str(replicate_num)], weights=GA.nodes[att]['weights'], k=1)
                                    point = (parameters[loc]['list_lat'+str(replicate_num)][idxs], parameters[loc]['list_lon'+str(replicate_num)][idxs])
                                    #point = (network.schools.loc[idxs[0], 'lat'], network.schools.loc[idxs[0], 'lon'])
                            else:

                                if parameters[loc]['locs'] == 'schools':
                                    idxs = random.choice(parameters[loc]['list_ids'+str(replicate_num)])
                                    point = (network.schools.loc[idxs, 'lat'], network.schools.loc[idxs, 'lon'])
                                elif parameters[loc]['locs'] == 'random':
                                    idxs = random.choice(parameters[loc]['list'+str(replicate_num)])
                                    point = (parameters[loc]['list_lat'+str(replicate_num)][idxs], parameters[loc]['list_lon'+str(replicate_num)][idxs])
                                    #print("heere ", point)
                                    #point = (network.schools.loc[idxs, 'lat'], network.schools.loc[idxs, 'lon'])
                    

                    #point = locations[(reqid*num_excl_loc)+loc_attempts]
                    #print(reqid, (reqid*num_excl_loc)+loc_attempts)

                    attributes[att] = point
                    attributes[att+'x'] = point[1]
                    attributes[att+'y'] = point[0]
                    
                    if point[1] != -1:
                        not_feasible_attribute = False
                        with profile_block("nearest_node_drive"):
                            #node_drive = ox.nearest_nodes(network.G_drive,point[1],point[0],)
                            node_drive = drive_finder.nearest(point[1], point[0])
                        with profile_block("nearest_node_walk"):
                            #node_walk = ox.nearest_nodes(network.G_walk, point[1], point[0])
                            node_walk =walk_finder.nearest(point[1], point[0])
                        
                        attributes[att+'node_drive'] = int(node_drive)
                        attributes[att+'node_walk'] = int(node_walk)

                        attributes[att+'zone'] = int(random_zone_id)

                    else:
                        not_feasible_attribute = True
                    
                    loc_attempts += 1
                
                if att == pu:         
                    if not_feasible_attribute:
                
                        feasible_data = False
                        break 

                if att == do:         
                    if not_feasible_attribute:
                
                        feasible_data = False
                        break 

                #remove this later
                
                if att == 'destination':         
                    if not_feasible_attribute:
                
                        feasible_data = False
                        break 
                
                
                if 'pdf' in GA.nodes[att]:

                    if att != 'reaction_time':

                        random.seed(seed_attribute)
                        rseed = np.random.uniform(0,1)
                        rseed = rseed * 1000
                        rseed = int(rseed)

                        if GA.nodes[att]['pdf'][0]['type'] == 'normal':

                            if ((att == 'time_stamp') and (len(time_stamps) > 0)):

                                    attributes[att] = int(time_stamps[reqid])

                            else:
                                norm.random_state = np.random.RandomState(seed=rseed)
                                attributes[att] = norm.rvs(loc=GA.nodes[att]['pdf'][0]['loc'], scale=GA.nodes[att]['pdf'][0]['scale'], size=1)
                                
                                if (GA.nodes[att]['type'] == 'time') or (GA.nodes[att]['type'] == 'integer'):
                                    attributes[att] = int(attributes[att][0])

                        
                        if GA.nodes[att]['pdf'][0]['type'] == 'uniform':


                            if 'weights' in GA.nodes[att]:

                                attributes[att] = random.choices(GA.nodes[att]['all_values'], weights=GA.nodes[att]['weights'], k=1)
                                attributes[att] = attributes[att][0]

                            else:

                                if ((att == 'time_stamp') and (len(time_stamps) > 0)):

                                    attributes[att] = int(time_stamps[reqid])

                                else:
                                    if (GA.nodes[att]['type'] == 'time') or (GA.nodes[att]['type'] == 'integer'):
                                        attributes[att] = int(np.random.randint(GA.nodes[att]['pdf'][0]['loc'], GA.nodes[att]['pdf'][0]['scale'] + GA.nodes[att]['pdf'][0]['loc'] + 1))

                                    else:
                                        uniform.random_state = np.random.RandomState(seed=rseed)
                                        attributes[att] = uniform.rvs(loc=GA.nodes[att]['pdf'][0]['loc'], scale=GA.nodes[att]['pdf'][0]['scale'], size=1)
                                        attributes[att] = attributes[att][0]



                        if GA.nodes[att]['pdf'][0]['type'] == 'cauchy':

                            cauchy.random_state = np.random.RandomState(seed=rseed)
                            attributes[att] = cauchy.rvs(loc=GA.nodes[att]['pdf'][0]['loc'], scale=GA.nodes[att]['pdf'][0]['scale'], size=1)

                            if (GA.nodes[att]['type'] == 'time') or (GA.nodes[att]['type'] == 'integer'):
                                attributes[att] = int(attributes[att])

                        if GA.nodes[att]['pdf'][0]['type'] == 'expon':

                            expon.random_state = np.random.RandomState(seed=rseed)
                            attributes[att] = expon.rvs(loc=GA.nodes[att]['pdf'][0]['loc'], scale=GA.nodes[att]['pdf'][0]['scale'], size=1)

                            if (GA.nodes[att]['type'] == 'time') or (GA.nodes[att]['type'] == 'integer'):
                                attributes[att] = int(attributes[att])

                        if GA.nodes[att]['pdf'][0]['type'] == 'gamma':

                            gamma.random_state = np.random.RandomState(seed=rseed)
                            mux = (GA.nodes[att]['pdf'][0]['loc'] + GA.nodes[att]['pdf'][0]['scale']) / 2
                            a_scale = mux / GA.nodes[att]['pdf'][0]['aux']
                            attributes[att] = gamma.rvs(a=GA.nodes[att]['pdf'][0]['aux'], scale=a_scale, size=1)

                            if (GA.nodes[att]['type'] == 'time') or (GA.nodes[att]['type'] == 'integer'):
                                attributes[att] = int(attributes[att])

                        if GA.nodes[att]['pdf'][0]['type'] == 'gilbrat':

                            gilbrat.random_state = np.random.RandomState(seed=rseed)
                            attributes[att] = gilbrat.rvs(loc=GA.nodes[att]['pdf'][0]['loc'], scale=GA.nodes[att]['pdf'][0]['scale'], size=1)

                            if (GA.nodes[att]['type'] == 'time') or (GA.nodes[att]['type'] == 'integer'):
                                attributes[att] = int(attributes[att])

                        if GA.nodes[att]['pdf'][0]['type'] == 'lognorm':

                            lognorm.random_state = np.random.RandomState(seed=rseed)
                            attributes[att] = lognorm.rvs(loc=GA.nodes[att]['pdf'][0]['loc'], scale=GA.nodes[att]['pdf'][0]['scale'], size=1)

                            if (GA.nodes[att]['type'] == 'time') or (GA.nodes[att]['type'] == 'integer'):
                                attributes[att] = int(attributes[att])

                        if GA.nodes[att]['pdf'][0]['type'] == 'powerlaw':

                            powerlaw.random_state = np.random.RandomState(seed=rseed)
                            attributes[att] = powerlaw.rvs(a=GA.nodes[att]['pdf'][0]['aux'], loc=GA.nodes[att]['pdf'][0]['loc'], scale=GA.nodes[att]['pdf'][0]['scale'], size=1)

                            if (GA.nodes[att]['type'] == 'time') or (GA.nodes[att]['type'] == 'integer'):
                                attributes[att] = int(attributes[att])

                        if GA.nodes[att]['pdf'][0]['type'] == 'wald':

                            wald.random_state = np.random.RandomState(seed=rseed)
                            attributes[att] = wald.rvs(loc=GA.nodes[att]['pdf'][0]['loc'], scale=GA.nodes[att]['pdf'][0]['scale'], size=1)

                            if (GA.nodes[att]['type'] == 'time') or (GA.nodes[att]['type'] == 'integer'):
                                attributes[att] = int(attributes[att])

                        if GA.nodes[att]['pdf'][0]['type'] == 'poisson':

                            poisson.random_state = np.random.RandomState(seed=rseed)
                            attributes[att] = poisson.rvs(mu=GA.nodes[att]['pdf'][0]['a'], size=1)
                            
                            if (GA.nodes[att]['type'] == 'time') or (GA.nodes[att]['type'] == 'integer'):
                                attributes[att] = int(attributes[att])
                    else:

                        attributes[att] = reaction_times[reqid]

                    
                elif 'expression' in GA.nodes[att]:

                    expression = GA.nodes[att]['expression']

                    if att == 'time_stamp':
                        static = np.random.uniform(0, 1)
                        #print(static)
                        if static < GA.nodes[att]['static_probability']:
                            expression = '0'
                    
                    for attx in sorted_attributes:

                        if attx in attributes:
                            expression = re.sub(attx, str(attributes[attx]), expression)                        
                    
                    try:
                        with profile_block("eval_expression"):
                            attributes[att] = eval_expression(expression)
                        
                        if (GA.nodes[att]['type'] == 'time') or (GA.nodes[att]['type'] == 'integer'):
                            attributes[att] = int(attributes[att])
                        
                    except (SyntaxError, NameError, ValueError, TypeError):

                        expression = re.split(r"[(,) ]", GA.nodes[att]['expression'])
                        
                        if expression[0] == 'dtt':

                            if (expression[1] in attributes) and (expression[2] in attributes):
                                node_drive1 = attributes[expression[1]+'node_drive']
                                node_drive2 = attributes[expression[2]+'node_drive']
                            else:
                                raise ValueError('expression '+GA.nodes[att]['expression']+' not possible to evaluate. check the parameters')

                            with profile_block("return_estimated_travel_time_drive"):
                                attributes[att] = network._return_estimated_travel_time_drive(node_drive1, node_drive2)

                        elif expression[0] == 'stops':

                            stops = []
                            stops_walking_distance = []

                            if (expression[1] in attributes):
                                node_walk = attributes[expression[1]+'node_walk']
                            else:
                                raise ValueError('expression '+GA.nodes[att]['expression']+' not possible to evaluate. check the parameters')
                            
                            if att == 'stops_orgn':
                                    pnt = Point(attributes['originx'], attributes['originy'])
                            else:
                                if att == 'stops_dest':
                                    pnt = Point(attributes['destinationx'], attributes['destinationy'])
                            index_inside_zone = -1
                            for indexz, zone in zonescsv.iterrows():

                                polygonz = shapely.wkt.loads(zone['polygon'])
                                if polygonz.contains(pnt):
                                    index_inside_zone = indexz
                                    break

                            all_zones = []
                            all_zones.append(index_inside_zone)
                            
                            all_zones.append(index_inside_zone-1)
                            all_zones.append(index_inside_zone+1)
                            for r in range(5):
                                all_zones.append(index_inside_zone-20+r)
                            for r in range(5):
                                all_zones.append(index_inside_zone-20-r)
                            for r in range(5):
                                all_zones.append(index_inside_zone+20-r)
                            for r in range(5):
                                all_zones.append(index_inside_zone+20+r)
                            
                            #print('zones')
                            #print(all_zones)
                            for z in all_zones:

                                try:
                                    stationsz = zonescsv.loc[z]['stations']
                                    stationsz = json.loads(stationsz)
                                    #print('stations')
                                    #print(stationsz) 

                                    for index in stationsz:

                                        osmid_possible_stop = int(network.bus_stations.loc[index, 'osmid_walk'])

                                        eta_walk = network.get_eta_walk(node_walk, osmid_possible_stop, attributes['walk_speed'])
                                        if (eta_walk >= 0) and (eta_walk <= attributes['max_walking']):
                                            stops.append(index)
                                            stops_walking_distance.append(eta_walk)
                                except KeyError:
                                    pass
                            
                            
                            '''
                            for index in network.bus_stations_ids:
                    
                                osmid_possible_stop = int(network.bus_stations.loc[index, 'osmid_walk'])

                                eta_walk = network.get_eta_walk(node_walk, osmid_possible_stop, attributes['walk_speed'])
                                if (eta_walk >= 0) and (eta_walk <= attributes['max_walking']):
                                    stops.append(index)
                                    stops_walking_distance.append(eta_walk)
                            '''

                            attributes[att] = stops
                            attributes[att+'_walking_distance'] = stops_walking_distance

                        elif expression[0] == 'walk':

                            if (expression[1] in attributes) and (expression[2] in attributes):
                                node_walk1 = attributes[expression[1]+'node_walk']
                                node_walk2 = attributes[expression[2]+'node_walk']
                            else:
                                raise ValueError('expression '+GA.nodes[att]['expression']+' not possible to evaluate. check the parameters')
                            
                            with profile_block("get_eta_walk"):
                                attributes[att] = network.get_eta_walk(node_walk1, node_walk2, attributes['walk_speed'])

                        elif expression[0] == 'dist_drive':

                            
                            if (expression[1] in attributes) and (expression[2] in attributes):
                                node_drive1 = attributes[expression[1]+'node_drive']
                                node_drive2 = attributes[expression[2]+'node_drive']
                            else:
                                raise ValueError('expression '+GA.nodes[att]['expression']+' not possible to evaluate. check the parameters')

                            with profile_block("return_estimated_distance_drive"):
                                attributes[att] = network._return_estimated_distance_drive(node_drive1, node_drive2)

                        else:
                            raise SyntaxError('expression '+GA.nodes[att]['expression']+' is not supported')
                

                #check constraints
                if 'constraints' in GA.nodes[att]:

                    not_feasible_attribute = False

                    for constraint in GA.nodes[att]['constraints']:

                        for attx in sorted_attributes:
                            if attx in attributes:
                                constraint = re.sub(attx, str(attributes[attx]), constraint) 

                        for paramx in parameters:
                            if 'value' in parameters[paramx]:
                                constraint = re.sub(paramx, str(parameters[paramx]['value']), constraint)                       
                        
                        with profile_block("eval_expression"):
                            check_constraint = eval_expression(constraint)
                        
                        if not check_constraint:
                            #print('hier')
                            #print(constraint)
                            not_feasible_attribute = True
                            exhaustion_iterations += 1
                            if 'expression' in GA.nodes[att]:
                                #this means that another attribute should be remaked because of this, therefore everything is discarded
                                exhaustion_iterations = 9999

                else:
                    not_feasible_attribute = False
           
            if not_feasible_attribute:
            
                feasible_data = False
                break

            
        
        if feasible_data:
            try:
                attributes['seed_location'] = seed_location
            except Exception as e:
                attributes['seed_location'] = -1
            attributes['reqid'] = reqid
            #print_profile()
            return attributes

    
    return attributes