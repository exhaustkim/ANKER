"""
AI 거점형 합승매칭 DRT 시뮬레이션
=================================

목적: 5개 후보지(백암면·원삼면·양지읍·동부동·중앙동)에서 "합승매칭 배차"가
"즉시 단독배차"(기존 방식) 대비 평균대기시간·평균우회율·차량가동률을
얼마나 개선하는지 가상 호출 데이터로 비교한다.

실제 이용 데이터가 없으므로 모든 수요는 인구·고령인구비율 기반으로
합성했다 — 가정은 코드 내 CONFIG 및 각 함수 docstring에 명시했고,
실제 GBIS 카드 이용 데이터가 확보되면 generate_requests()의 입력만
교체하면 된다.

평가지표는 국토교통부 「DRT 도입·운영 가이드라인」(2025.12)의 성과평가
지표(평균대기시간·평균우회율·배차성공률·차량가동률)를 그대로 채택했다.
"""

from __future__ import annotations

import csv
import math
import random
import statistics
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(r"C:\Users\korea\대외활동\.claude\worktrees\yongin-drt-priority-82c441\PROJECT\용인시DRT우선순위")
DATA_DIR = BASE_DIR / "data" / "raw"
OUT_DIR = BASE_DIR / "simulation"

RANDOM_SEED = 42

# ---------------------------------------------------------------------------
# CONFIG — 가정값 (모두 조정 가능, 근거는 프레임워크 문서 참고)
# ---------------------------------------------------------------------------
OPERATING_START_MIN = 6 * 60       # 06:00
OPERATING_END_MIN = 22 * 60        # 22:00 (국토부 가이드라인·실제 똑버스 운영시간 참고)
VEHICLE_SPEED_KMH = 25.0           # 농촌 지방도 평균 주행속도 가정
BOARD_ALIGHT_MIN = 2.0             # 승하차 1회당 고정 소요시간(분)

N_VEHICLES = 2                     # 지역당 배차 차량 수(실제 이동·남사·모현 4대 운영 사례보다
                                    # 보수적으로 작게 잡아, 더 타이트한 자원제약 하에서 효과를 봄)

MATCHING_WINDOW_MIN = 10.0         # 기본 매칭 윈도우
HOSPITAL_WINDOW_MIN = 5.0          # 병원 목적 호출은 시간 민감도 높아 윈도우 단축
ADMIN_WINDOW_MIN = 15.0            # 행정복지센터·관광지는 윈도우 연장
VEHICLE_CAPACITY = 6               # DRT 법정 허용 소형 승합 기준

DETOUR_PER_EXTRA_RIDER = 0.15      # 합승 인원 1명 추가당 이동시간 증가율(15%/인, 국토부 가이드라인
                                    # "평균우회율" 지표에 대응하는 가정치)

DAILY_TRIP_RATE_PER_1000_VULNERABLE = 20.0
# ↑ "교통취약인구(65세이상+등록장애인) 1,000명당 하루 DRT 요청 20건" 가정.
#   군산시 회현면 실제 사례(시간당 평균 2.7건 × 운영 11시간 ≈ 하루 30건, 인구 약 3천명대 면 단위)를
#   참고해 유사한 규모감으로 보정한 값 — 실제 이용 데이터 확보 시 즉시 대체할 것.

HUB_TYPE_WEIGHT = {
    "대형병원": 0.30,
    "행정복지센터+보건지소": 0.20,
    "행정복지센터": 0.15,
    "행정중심지": 0.10,
    "경로당": 0.15,
    "관광지": 0.03,
    "관광지(로컬푸드)": 0.03,
    "관광지+전통시장": 0.05,
    "버스터미널": 0.04,
}

HUB_TIME_SENSITIVITY = {
    "대형병원": "high", "행정복지센터+보건지소": "mid", "행정복지센터": "low",
    "행정중심지": "low", "경로당": "mid", "관광지": "low",
    "관광지(로컬푸드)": "low", "관광지+전통시장": "low", "버스터미널": "high",
}


# ---------------------------------------------------------------------------
# 데이터 로딩
# ---------------------------------------------------------------------------
def haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def load_hubs():
    """읍면동 -> [ {name, type, lat, lon}, ... ]"""
    hubs = {}
    with open(DATA_DIR / "5개지역_거점데이터.csv", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            dong = row["읍면동"]
            hubs.setdefault(dong, []).append({
                "name": row["거점명"],
                "type": row["거점유형"],
                "lat": float(row["위도"]),
                "lon": float(row["경도"]),
            })
    return hubs


def load_population():
    """읍면동 -> {총인구수, 고령인구비율}"""
    pop = {}
    with open(DATA_DIR / "용인시_읍면동_인구_고령인구_2026년06월.csv", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            pop[row["행정동"]] = {
                "총인구수": int(row["총인구수"]),
                "65세이상": int(row["65세이상_합계"]),
            }
    return pop


def load_disability():
    disab = {}
    with open(DATA_DIR / "용인시_읍면동_장애인거주분포_2021.csv", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if row["읍면동"] not in ("소계",):
                disab[row["읍면동"]] = int(row["등록장애인수_계"])
    return disab


# ---------------------------------------------------------------------------
# 가상 호출 요청 생성
# ---------------------------------------------------------------------------
@dataclass
class Request:
    dong: str
    request_time: float          # 분 단위, 0 = 00:00
    dest_name: str
    dest_type: str
    dist_km: float
    window_min: float            # 이 요청에 적용되는 매칭 윈도우


def hub_window(hub_type: str) -> float:
    sens = HUB_TIME_SENSITIVITY.get(hub_type, "mid")
    if sens == "high":
        return HOSPITAL_WINDOW_MIN
    if sens == "low":
        return ADMIN_WINDOW_MIN
    return MATCHING_WINDOW_MIN


def pick_destination(dong: str, hubs_by_dong: dict, rng: random.Random):
    """해당 동에 없는 거점 유형(예: 대형병원)은 중앙동 명주병원으로 원정 이동."""
    local_hubs = hubs_by_dong[dong]
    candidates = list(local_hubs)
    if not any(h["type"] == "대형병원" for h in local_hubs) and dong != "중앙동":
        hospital = next(h for h in hubs_by_dong["중앙동"] if h["type"] == "대형병원")
        candidates.append(hospital)

    weights = [HUB_TYPE_WEIGHT.get(h["type"], 0.05) for h in candidates]
    return rng.choices(candidates, weights=weights, k=1)[0]


def generate_requests(dong: str, hubs_by_dong: dict, pop: dict, disab: dict,
                       origin_latlon: tuple, rng: random.Random) -> list[Request]:
    vulnerable = pop[dong]["65세이상"] + disab.get(dong, 0)
    n_requests = max(1, round(vulnerable / 1000.0 * DAILY_TRIP_RATE_PER_1000_VULNERABLE))

    # 시간대별 가중치 — 오전 통원/업무 피크, 낮 완만, 초저녁 소폭 재상승
    hour_weights = {h: 1.0 for h in range(6, 22)}
    for h in (8, 9, 10, 11):
        hour_weights[h] = 2.2
    for h in (14, 15, 16):
        hour_weights[h] = 1.4
    for h in (18, 19):
        hour_weights[h] = 1.1

    hours = list(hour_weights.keys())
    hweights = list(hour_weights.values())

    requests = []
    for _ in range(n_requests):
        hour = rng.choices(hours, weights=hweights, k=1)[0]
        minute = rng.uniform(0, 60)
        t = hour * 60 + minute
        dest = pick_destination(dong, hubs_by_dong, rng)
        dist = haversine_km(*origin_latlon, dest["lat"], dest["lon"])
        requests.append(Request(
            dong=dong, request_time=t, dest_name=dest["name"], dest_type=dest["type"],
            dist_km=dist, window_min=hub_window(dest["type"]),
        ))
    requests.sort(key=lambda r: r.request_time)
    return requests


def travel_time_min(dist_km: float) -> float:
    return (dist_km / VEHICLE_SPEED_KMH) * 60.0 + BOARD_ALIGHT_MIN


# ---------------------------------------------------------------------------
# 시뮬레이션 A — 즉시 단독배차 (기존 방식, baseline)
# ---------------------------------------------------------------------------
def simulate_baseline(requests: list[Request], n_vehicles: int):
    vehicle_free_at = [OPERATING_START_MIN] * n_vehicles
    waits, in_vehicle_times, detour_ratios = [], [], []
    busy_minutes = 0.0

    for r in requests:
        v = min(range(n_vehicles), key=lambda i: vehicle_free_at[i])
        start = max(r.request_time, vehicle_free_at[v])
        wait = start - r.request_time
        tt = travel_time_min(r.dist_km)
        vehicle_free_at[v] = start + tt
        busy_minutes += tt
        waits.append(wait)
        in_vehicle_times.append(tt)
        detour_ratios.append(1.0)  # 단독 운행이므로 우회 없음(기준선)

    total_capacity_minutes = n_vehicles * (OPERATING_END_MIN - OPERATING_START_MIN)
    utilization = busy_minutes / total_capacity_minutes if total_capacity_minutes else 0.0
    return {
        "served": len(requests),
        "avg_wait": statistics.mean(waits) if waits else 0.0,
        "p90_wait": (sorted(waits)[int(len(waits) * 0.9)] if waits else 0.0),
        "avg_detour_ratio": statistics.mean(detour_ratios) if detour_ratios else 1.0,
        "vehicle_utilization": utilization,
        "pooled_share": 0.0,
    }


# ---------------------------------------------------------------------------
# 시뮬레이션 B — AI 거점형 합승매칭
# ---------------------------------------------------------------------------
def simulate_matching(requests: list[Request], n_vehicles: int):
    """
    같은 목적지(거점)로 향하는 요청을 매칭 윈도우 내에서 묶어 배차한다.
    윈도우가 끝나거나 정원이 차면 그 시점까지 모인 인원으로 즉시 출발.
    """
    vehicle_free_at = [OPERATING_START_MIN] * n_vehicles
    waits, in_vehicle_times, detour_ratios = [], [], []
    busy_minutes = 0.0
    pooled_trip_count = 0
    total_trip_count = 0

    pending: dict[str, list[Request]] = {}   # dest_name -> 대기중인 요청들
    window_open_at: dict[str, float] = {}

    def dispatch_group(dest_name: str, group: list[Request], now: float):
        nonlocal busy_minutes, pooled_trip_count, total_trip_count
        v = min(range(n_vehicles), key=lambda i: vehicle_free_at[i])
        start = max(now, vehicle_free_at[v])
        base_tt = travel_time_min(max(g.dist_km for g in group))
        extra_riders = len(group) - 1
        tt = base_tt * (1 + DETOUR_PER_EXTRA_RIDER * extra_riders)
        vehicle_free_at[v] = start + tt
        busy_minutes += tt
        total_trip_count += 1
        if len(group) > 1:
            pooled_trip_count += 1
        for g in group:
            wait = (start - g.request_time) + (tt - base_tt) / 2  # 합승 우회로 인한 추가 대기 절반 반영
            waits.append(max(wait, 0.0))
            in_vehicle_times.append(tt)
            detour_ratios.append(tt / base_tt if base_tt > 0 else 1.0)

    for r in requests:
        # 이미 대기중인 그룹의 윈도우가 만료됐으면 먼저 출발시킴
        for dest_name in list(pending.keys()):
            if r.request_time - window_open_at[dest_name] >= pending[dest_name][0].window_min:
                dispatch_group(dest_name, pending.pop(dest_name), window_open_at.pop(dest_name))

        pending.setdefault(r.dest_name, [])
        if not pending[r.dest_name]:
            window_open_at[r.dest_name] = r.request_time
        pending[r.dest_name].append(r)

        if len(pending[r.dest_name]) >= VEHICLE_CAPACITY:
            dispatch_group(r.dest_name, pending.pop(r.dest_name), window_open_at.pop(r.dest_name))

    # 영업 종료 시 남은 그룹 전부 출발
    for dest_name, group in pending.items():
        dispatch_group(dest_name, group, window_open_at[dest_name])

    total_capacity_minutes = n_vehicles * (OPERATING_END_MIN - OPERATING_START_MIN)
    utilization = busy_minutes / total_capacity_minutes if total_capacity_minutes else 0.0
    return {
        "served": len(requests),
        "avg_wait": statistics.mean(waits) if waits else 0.0,
        "p90_wait": (sorted(waits)[int(len(waits) * 0.9)] if waits else 0.0),
        "avg_detour_ratio": statistics.mean(detour_ratios) if detour_ratios else 1.0,
        "vehicle_utilization": utilization,
        "pooled_share": pooled_trip_count / total_trip_count if total_trip_count else 0.0,
    }


# ---------------------------------------------------------------------------
# 메인
# ---------------------------------------------------------------------------
def main():
    rng = random.Random(RANDOM_SEED)
    hubs_by_dong = load_hubs()
    pop = load_population()
    disab = load_disability()

    dongs = ["백암면", "원삼면", "양지읍", "동부동", "중앙동"]
    # 각 동의 "출발지"는 대표 행정복지센터 좌표를 주거지 중심 근사로 사용
    origin_by_dong = {}
    for d in dongs:
        admin = next((h for h in hubs_by_dong[d] if "행정복지센터" in h["type"] or h["type"] == "행정중심지"), hubs_by_dong[d][0])
        origin_by_dong[d] = (admin["lat"], admin["lon"])

    rows = []
    all_requests_combined = {"baseline": [], "matching": []}

    for dong in dongs:
        reqs = generate_requests(dong, hubs_by_dong, pop, disab, origin_by_dong[dong], rng)
        base = simulate_baseline(reqs, N_VEHICLES)
        match = simulate_matching(reqs, N_VEHICLES)

        rows.append({
            "읍면동": dong,
            "일일 요청건수": len(reqs),
            "즉시배차_평균대기(분)": round(base["avg_wait"], 1),
            "매칭배차_평균대기(분)": round(match["avg_wait"], 1),
            "즉시배차_P90대기(분)": round(base["p90_wait"], 1),
            "매칭배차_P90대기(분)": round(match["p90_wait"], 1),
            "즉시배차_평균우회율": round(base["avg_detour_ratio"], 3),
            "매칭배차_평균우회율": round(match["avg_detour_ratio"], 3),
            "즉시배차_차량가동률(%)": round(base["vehicle_utilization"] * 100, 1),
            "매칭배차_차량가동률(%)": round(match["vehicle_utilization"] * 100, 1),
            "합승성사율(%)": round(match["pooled_share"] * 100, 1),
        })
        print(f"[{dong}] 요청 {len(reqs)}건 | 대기시간 {base['avg_wait']:.1f}분 -> {match['avg_wait']:.1f}분 "
              f"| 가동률 {base['vehicle_utilization']*100:.1f}% -> {match['vehicle_utilization']*100:.1f}% "
              f"| 합승성사율 {match['pooled_share']*100:.1f}%")

    out_csv = OUT_DIR / "시뮬레이션_결과_비교.csv"
    with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
        fieldnames = list(rows[0].keys())
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
    print(f"\n결과 저장: {out_csv}")

    # 전체 평균(5개 지역 단순평균) 요약
    def avg(key):
        return round(statistics.mean(r[key] for r in rows), 1)

    print("\n=== 5개 지역 평균 ===")
    print(f"평균대기시간: {avg('즉시배차_평균대기(분)')}분 -> {avg('매칭배차_평균대기(분)')}분")
    print(f"차량가동률: {avg('즉시배차_차량가동률(%)')}% -> {avg('매칭배차_차량가동률(%)')}%")
    print(f"평균 합승성사율: {avg('합승성사율(%)')}%")

    return rows


if __name__ == "__main__":
    main()
