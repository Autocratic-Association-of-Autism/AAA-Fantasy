"""ESPN-sourced postseason pairings; never infer a bracket or bye opponent."""
from collections import Counter

def calendar_phase(current,regular):
    current,regular=int(current),int(regular)
    if not 1<=regular<=18 or not 1<=current<=18:
        raise ValueError("Invalid NFL scoring-week or regular-season length")
    return "POSTSEASON" if current>regular else "REGULAR_SEASON"

def actual_pairings(matchups,week,known_ids):
    """Retain only verified two-sided box scores; single-sided entries are byes."""
    known=set(int(x) for x in known_ids)
    seen=set();pairs=[];byes=[]
    for m in matchups:
        if int(m["week"])!=int(week):continue
        ids=[]
        for side in ("home","away"):
            raw=m.get(side+"_team_id")
            if raw in ("",None):continue
            tid=int(raw)
            if tid not in known or tid in seen:
                raise ValueError("Unknown or duplicate postseason team: "+str(tid))
            seen.add(tid);ids.append(tid)
        if len(ids)==2:
            pairs.append({"week":int(week),"team_a_id":ids[0],"team_a":m["home_team"],
                          "team_b_id":ids[1],"team_b":m["away_team"],
                          "is_future":False,"is_regular_season":False,
                          "matchup_type":m.get("matchup_type",""),"source":"ESPN_CURRENT_BOX_SCORE"})
        elif len(ids)==1:
            byes.append(ids[0])
        else:raise ValueError("Postseason entry has no known team")
    if not pairs:raise ValueError("No verified postseason matchup pairs")
    return pairs,byes,sorted(known-seen)

def opponent_for_week(snapshot,week,team_id):
    league=snapshot["League"][0]
    if int(week)>int(league["regular_season_weeks"]):
        if int(week)!=int(league["current_week"]):
            raise ValueError("Future playoff matchup has not been verified by ESPN")
        matches=[r for r in snapshot["Season_Schedule"] if int(r["week"])==int(week)
                 and r.get("source")=="ESPN_CURRENT_BOX_SCORE"
                 and int(team_id) in (int(r["team_a_id"]),int(r["team_b_id"]))]
        if not matches:
            byes=league.get("postseason_bye_team_ids",[])
            if int(team_id) in byes:return None
            raise ValueError("No verified current postseason pairing or bye for requested team")
    else:
        matches=[r for r in snapshot["Season_Schedule"] if int(r["week"])==int(week)
                 and int(team_id) in (int(r["team_a_id"]),int(r["team_b_id"]))]
    if len(matches)!=1:raise ValueError("Missing or ambiguous scheduled matchup")
    m=matches[0];a,b=int(m["team_a_id"]),int(m["team_b_id"])
    return b if a==int(team_id) else a
