import math
import uuid
import time
import random
from src.config import load_config
from src.road_router import generate_road_route, load_campus_graph, random_start, sample_by_chord
from utils.auxiliary_util import haversine_distance, log_output, TRACK_POINT_DECIMAL_PLACES, get_current_epoch_ms, SportsUploaderError

def split_track_into_segments(all_points_with_time, total_duration_sec, min_segment_points=5, stop_check_cb=None):
    """
    将所有带有locatetime的轨迹点拆分为多个轨迹段。
    并分配不同的 status 和 tstate。
    """
    tracks = []

    status_map = {
        "normal": "0",
        "stop": "0",
        "invalid": "2",
    }

    if not all_points_with_time:
        return tracks

    n_total = len(all_points_with_time)
    # last_idx: 已消耗的最后一个点下标;后续每段以它作为共享起点
    last_idx = -1

    while last_idx < n_total - 1:
        if stop_check_cb and stop_check_cb():
            log_output("轨迹生成被中断。", "warning")
            raise SportsUploaderError("任务已停止。")

        remaining_points = n_total - 1 - last_idx
        if remaining_points <= min_segment_points:
            segment_length = remaining_points
        else:
            segment_length = random.randint(min_segment_points, max(min_segment_points, remaining_points // 3))

        segment_points = all_points_with_time[max(last_idx, 0): last_idx + 1 + segment_length]
        last_idx += segment_length

        rand_val = random.random()
        if rand_val < 0.8:
            segment_status = "normal"
        elif rand_val < 0.9:
            segment_status = "invalid"
        else:
            segment_status = "stop"

        segment_tstate = status_map.get(segment_status, "0")

        segment_distance = 0
        if len(segment_points) > 1:
            for i in range(len(segment_points) - 1):
                p1 = segment_points[i]['latLng']
                p2 = segment_points[i + 1]['latLng']
                segment_distance += haversine_distance(p1['latitude'], p1['longitude'], p2['latitude'], p2['longitude'])

        segment_start_time_ms = segment_points[0]['locatetime']
        segment_end_time_ms = segment_points[-1]['locatetime']
        segment_duration_sec = math.ceil((segment_end_time_ms - segment_start_time_ms) / 1000)

        tracks.append({
            "counts": len(segment_points),
            "distance": segment_distance,
            "duration": segment_duration_sec,
            "points": segment_points,
            "status": segment_status,
            "trid": str(uuid.uuid4()),
            "tstate": segment_tstate,
            "stime": segment_start_time_ms // 1000,
            "etime": segment_end_time_ms // 1000
        })

    return tracks


def generate_running_data_payload(config, required_signpoints, point_rules_data, log_cb=None, stop_check_cb=None):
    """
    生成符合POST请求体格式的跑步数据，并整合打卡点。
    """
    # 从配置文件读取参数
    app_config = load_config()
    
    # 判断是否使用随机参数
    use_random_params = app_config.get("参数随机", False)
    
    if use_random_params:
        # 随机距离
        dist_min = app_config.get("距离最小_米", 4000)
        dist_max = app_config.get("距离最大_米", 6000)
        target_distance_m = random.randint(dist_min, dist_max)
        
        # 随机配速
        pace_min = app_config.get("配速最小_分钟每公里", 3.5)
        pace_max = app_config.get("配速最大_分钟每公里", 5.0)
        pace_min_per_km = round(random.uniform(pace_min, pace_max), 1)
    else:
        target_distance_m = app_config.get("每日距离_米", 5000)
        pace_min_per_km = app_config.get("配速_分钟每公里", 3.5)
    
    interval_seconds = int(app_config.get("GPS采样间隔_秒", config.get('INTERVAL_SECONDS', 3)))
    if interval_seconds <= 0:
        interval_seconds = 3

    # 总时长取整秒(向上取整,保证速度不超过设定配速),采样点数 = 间隔数 + 1
    total_duration_sec = max(1, math.ceil(pace_min_per_km * 60 * (target_distance_m / 1000.0) - 1e-9))
    num_intervals = max(1, math.ceil(total_duration_sec / interval_seconds))
    # 各步时长(最后一步可能不足一个采样间隔),步长与之成比例,速度恒定
    step_secs = [interval_seconds] * (num_intervals - 1)
    step_secs.append(total_duration_sec - interval_seconds * (num_intervals - 1))

    # 起点经纬度(优先从配置文件读取)
    start_lat = float(app_config.get("起点纬度", config.get('START_LATITUDE', 31.031599)))
    start_lon = float(app_config.get("起点经度", config.get('START_LONGITUDE', 121.442938)))

    sampled = None
    if app_config.get("沿道路跑步", True):
        graph = load_campus_graph()
        if graph is None:
            log_output("未能加载校园路网,回退为直线轨迹。", "warning", log_cb)
        else:
            start_edge = None
            if app_config.get("起点随机", True):
                start_lat, start_lon, ea, eb = random_start(graph)
                start_edge = (ea, eb)
            # 弦长 <= 弧长,故需要比目标更长的路线;不够则加大倍数重试
            for mult in (1.3, 1.8, 2.5, 3.5):
                route = generate_road_route(start_lat, start_lon, target_distance_m * mult + 200,
                                            graph=graph, start_edge=start_edge)
                sampled, complete = sample_by_chord(route, num_intervals, target_distance_m, step_secs)
                if complete:
                    break
            if not complete:
                sampled = sampled + [sampled[-1]] * (num_intervals + 1 - len(sampled))

    if sampled is None:
        # 直线回退:正东方向的两点折线
        meters_per_deg_lon = math.radians(1) * 6371000 * math.cos(math.radians(start_lat))
        end_lon = start_lon + (target_distance_m * 1.1 + 10) / meters_per_deg_lon
        sampled, _ = sample_by_chord([(start_lat, start_lon), (start_lat, end_lon)],
                                     num_intervals, target_distance_m, step_secs)
        sampled = sampled + [sampled[-1]] * (num_intervals + 1 - len(sampled))

    full_interpolated_points_with_time = []
    start_ms = config['START_TIME_EPOCH_MS'] if config.get('START_TIME_EPOCH_MS') is not None else get_current_epoch_ms()

    for i, (point_lat, point_lon) in enumerate(sampled):
        if stop_check_cb and stop_check_cb():
            log_output("轨迹生成被中断。", "warning")
            raise SportsUploaderError("任务已停止。")

        formatted_lat = f"{point_lat:.{TRACK_POINT_DECIMAL_PLACES}f}"
        formatted_lon = f"{point_lon:.{TRACK_POINT_DECIMAL_PLACES}f}"
        elapsed_sec = min(i * interval_seconds, total_duration_sec)

        full_interpolated_points_with_time.append({
            "latLng": {"latitude": float(formatted_lat), "longitude": float(formatted_lon)},
            "location": f"{formatted_lon},{formatted_lat}",
            "step": 0,
            "locatetime": start_ms + elapsed_sec * 1000
        })

    actual_total_duration_sec = 0
    if full_interpolated_points_with_time:
        actual_total_duration_sec = math.ceil((full_interpolated_points_with_time[-1]['locatetime']
                                               - full_interpolated_points_with_time[0]['locatetime']) / 1000)

    tracks_list = split_track_into_segments(full_interpolated_points_with_time, actual_total_duration_sec, stop_check_cb=stop_check_cb)
    actual_total_distance = sum(t['distance'] for t in tracks_list)

    run_id = point_rules_data.get('rules', {}).get('id', 6)
    if run_id == 6:
        run_id = 9

    sp_avg = 0
    if actual_total_distance > 0 and actual_total_duration_sec > 0:
        sp_avg = actual_total_duration_sec / (actual_total_distance / 1000) / 60
        sp_avg = round(sp_avg)

    rules_meta = point_rules_data.get('rules', {})
    min_sp_s_per_km = rules_meta.get('spmin', 180)
    max_sp_s_per_km = rules_meta.get('spmax', 540)

    sp_avg_s_per_km = sp_avg * 60 if sp_avg > 0 else 0

    if actual_total_distance > 0:
        if sp_avg_s_per_km < min_sp_s_per_km:
            log_output(f"Warning: Calculated pace {sp_avg} min/km ({sp_avg_s_per_km:.0f} s/km) is faster than {min_sp_s_per_km / 60:.0f} min/km ({min_sp_s_per_km:.0f} s/km). Adjusting to minimum allowed pace.", "warning", log_cb)
            sp_avg = math.ceil(min_sp_s_per_km / 60)
        elif sp_avg_s_per_km > max_sp_s_per_km:
            log_output(f"Warning: Calculated pace {sp_avg} min/km ({sp_avg_s_per_km:.0f} s/km) is slower than {max_sp_s_per_km / 60:.0f} min/km ({max_sp_s_per_km:.0f} s/km). Adjusting to maximum allowed pace.", "warning", log_cb)
            sp_avg = math.floor(max_sp_s_per_km / 60)

    request_body = [
        {
            "fravg": 0,
            "id": run_id,
            "sid": str(uuid.uuid4()),
            "signpoints": [],
            "spavg": sp_avg,
            "state": "0",
            "tracks": tracks_list,
            "userId": config['USER_ID']
        }
    ]
    return request_body, actual_total_distance, actual_total_duration_sec