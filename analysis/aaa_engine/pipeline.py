"""Automated forecast: download validated snapshot, backtest, schedule gate, optimization."""
from __future__ import annotations
from datetime import datetime,timezone
from pathlib import Path
import json,sys,hashlib,os
from .download_export import download_export
from .refresh_guard import snapshot_freshness
from .fetch_kickoffs import fetch
from .validate import validate
from .cli import summarize
from .workload import download, make_report
from .contextual import download_snaps, contextualize
from .prospective import prospective_report
from .prospective_integrated import report as strict_prospective_report
from .decision_backtest import backtest as decision_backtest
from .injury_context import download_injuries, enrich as enrich_injury_context
from .game_environment import download_pbp, build as build_game_environment
from .game_environment_backtest import evaluate as evaluate_game_environment
from .waiver_scout import scan as scan_waiver_context
from .opportunity_v2 import forecast_report as opportunity_v2_report, retrospective as opportunity_v2_backtest
from .game_first import (VERSION as GAME_FIRST_VERSION, completion_gate, analysis_snapshot,
                         team_records, forecast_report as game_first_report, backtest as game_first_backtest)
from .participation_risk import (VERSION as PARTICIPATION_VERSION, build_index as participation_index,
                                 cases as participation_cases, retrospective as participation_backtest,
                                 report as participation_report)
from .special_teams import (VERSION as SPECIAL_VERSION, training_rows as special_training_rows,
                            backtest as special_backtest, forecast as special_forecast)
from .distributions import (VERSION as DISTRIBUTION_VERSION, backtest as distribution_backtest,
                            forecast as distribution_forecast)
from .matchup_win import (VERSION as WIN_VERSION, backtest as win_backtest, forecast as win_forecast)
from .manager_behavior import (VERSION as MANAGER_VERSION, run_backtest as manager_backtest, forecast as manager_forecast)
from .transaction_value import (VERSION as TRANSACTION_VERSION, report as transaction_report, backtest as transaction_backtest)
from .season_simulation import (VERSION as SEASON_VERSION, report as season_report, replay as season_replay)
from .integrated_audit import audit as integrated_audit, capture_espn, blend_forecast


def run(repo, token, export_run_id=0, output_dir='forecast_output', week=None):
    out=Path(output_dir);out.mkdir(parents=True,exist_ok=True)
    info=download_export(repo,export_run_id,token,str(out/'current_export.json'))
    snapshot=json.loads((out/'current_export.json').read_text())
    freshness=snapshot_freshness(snapshot['League'][0]['exported_utc'],datetime.now(timezone.utc),info['workflow_run'])
    (out/'data_freshness.json').write_text(json.dumps(freshness,indent=2))
    if not freshness['actionable']:
        raise ValueError(freshness['status']+': age_minutes='+str(freshness['age_minutes']))
    validation=validate(snapshot)
    (out/'validation.json').write_text(json.dumps(validation,indent=2))
    current=int(snapshot['League'][0]['current_week'])
    year=int(snapshot['League'][0]['season'])
    now=datetime.now(timezone.utc)
    current_schedule=None
    if week is None:
        schedule=fetch(year,current)
        current_schedule=schedule
        remaining=sum(datetime.fromisoformat(t.replace('Z','+00:00'))>now
                      for t in schedule['kickoffs'].values())//2
        if remaining<2 and current<int(snapshot['League'][0]['regular_season_weeks']):
            week=current+1;schedule=fetch(year,week)
        else:week=current
    else:schedule=fetch(year,week)
    try:
        current_schedule=current_schedule or (schedule if week==current else fetch(year,current))
        gate=completion_gate(snapshot,current_schedule)
    except Exception as exc:
        gate={'status':'BLOCKED_CURRENT_WEEK_COMPLETION_CHECK','espn_current_week':current,
              'completed_through_week':current-1,'reason':str(exc),'standings_advanced':False}
    (out/'week_completion.json').write_text(json.dumps(gate,indent=2))
    (out/'nfl_kickoffs.json').write_text(json.dumps(schedule,indent=2))
    context_file=os.environ.get('FORECAST_CONTEXT_FILE')
    context=json.loads(Path(context_file).read_text()) if context_file else {}
    forecast=summarize(snapshot,week,1,now.isoformat(),schedule,context=context)
    forecast['data_freshness']=freshness
    forecast['source_run_id']=info['workflow_run']
    forecast['snapshot_sha256']=hashlib.sha256((out/'current_export.json').read_bytes()).hexdigest()
    forecast['schedule_sha256']=hashlib.sha256((out/'nfl_kickoffs.json').read_bytes()).hexdigest()
    # Workload forecast is a separately identified experimental track. Never
    # label the validated baseline run failed merely because a public data
    # provider is temporarily unavailable; report an explicit blocked state.
    try:
        stats, provenance=download(year,now.isoformat())
        workload=make_report(snapshot,forecast,schedule,stats,provenance)
        try:
            snaps, snap_source=download_snaps(year,now.isoformat())
        except Exception as snap_exc:
            snaps=None
            snap_source={"status":"SNAP_SOURCE_UNAVAILABLE",
                         "reason":str(snap_exc)}
        try:
            workload=contextualize(workload,stats,snaps,schedule,
                                   {"snap_counts":snap_source,
                                    "player_stats":provenance},context)
        except Exception as context_exc:
            workload["context_status"]="CONTEXT_BLOCKED"
            workload["context_reason"]=str(context_exc)
        # nflverse weekly report is sourced, but it does not confirm game-day
        # inactives. Injury reports inform a review flag, not a fabricated
        # snap-limit multiplier or an automatic replacement of the base model.
        injuries=None
        try:
            injuries, injury_source=download_injuries(year,now.isoformat())
            workload=enrich_injury_context(workload,injuries,injury_source,context)
        except Exception as injury_exc:
            workload["injury_context_status"]="BLOCKED_OR_UNAVAILABLE"
            workload["injury_context_reason"]=str(injury_exc)
            workload["injury_source"]=None
        # Play-level game environment: both sides' pace, drive opportunities,
        # opponent pass rush, position-specific volume and red zone. Observed
        # evidence and experimental lineup candidates are separate from the
        # primary AAA lineup and cannot silently alter it.
        try:
            pbp,game_source=download_pbp(year,workload["historical_cutoff_week"],
                                         now.isoformat())
            workload=build_game_environment(workload,pbp,schedule,snapshot,injuries)
            workload["game_environment"]["source"]=game_source
        except Exception as environment_exc:
            workload["game_environment"]={
                "status":"BLOCKED_SOURCE_OR_SCHEMA_UNAVAILABLE",
                "reason":str(environment_exc),
                "primary_model_changed":False,
                "note":"Existing baseline and workload remain unchanged."}
    except Exception as exc:
        workload={'status':'BLOCKED_WORKLOAD_DATA_UNAVAILABLE',
                  'reason':str(exc),
                  'fallback':'Use original baseline; do not invent workload inputs'}
    workload["model_version"]="v6-smoothed-opportunities"
    if isinstance(workload.get("game_environment"),dict):
        workload["game_environment"]["model_version"]="v9-context-shadow"
    (out/'workload_forecast.json').write_text(json.dumps(workload,indent=2))
    try:
        waiver_preview=scan_waiver_context(
            snapshot,stats,workload.get("game_environment",{}),schedule)
    except Exception as error:
        waiver_preview={"status":"BLOCKED_WAIVER_MATCHUP_SCOUTING",
                        "reason":str(error),
                        "note":"No claim or points recommendation made."}
    (out/'waiver_game_environment.json').write_text(
        json.dumps(waiver_preview,indent=2))
    try:
        env_validation=evaluate_game_environment(
            snapshot,stats,pbp,
            forecast["calibration"]["shrink"],
            forecast["calibration"]["recent"])
    except Exception as error:
        env_validation={
            "status":"BLOCKED_OR_UNAVAILABLE",
            "reason":str(error),
            "promotion_eligible":False}
    (out/'game_environment_backtest.json').write_text(
        json.dumps(env_validation,indent=2))
    # v2 is a separate shadow artifact. Never overwrite the production v5
    # forecasts or the existing v6 and v9 comparison reports.
    try:
        v2 = opportunity_v2_report(snapshot,forecast,workload,stats,pbp,schedule)
        v2_validation = opportunity_v2_backtest(
            snapshot,stats,pbp,
            forecast["calibration"]["shrink"],
            forecast["calibration"]["recent"])
    except Exception as error:
        v2={"status":"BLOCKED_V2_INPUT_OR_MODEL","reason":str(error),
            "applied_to_primary_model":False}
        v2_validation={"status":"BLOCKED_V2_BACKTEST",
                       "reason":str(error),"promotion_eligible":False}
    (out/'opportunity_v2_forecast.json').write_text(json.dumps(v2,indent=2))
    (out/'opportunity_v2_backtest.json').write_text(json.dumps(v2_validation,indent=2))
    # Independent shadow-only game-first experiment; never change v5 means.
    # The ESPN scoring period may lag NFL finals. Extend ONLY the shadow
    # input cutoff after final-status and full fantasy-score reconciliation.
    shadow_cutoff=current-1
    shadow_source=None
    try:
        shadow_pbp=pbp
        shadow_source=workload.get("game_environment",{}).get("source")
        requested_cutoff=int(gate["completed_through_week"])
        if requested_cutoff>shadow_cutoff:
            try:
                more_pbp,more_source=download_pbp(year,requested_cutoff,now.isoformat())
                rec=team_records(stats,more_pbp,requested_cutoff)
                from .engine import team_key
                scheduled={team_key(t) for g in current_schedule["games"] for t in g["teams"]}
                observed={t for (w,t) in rec if w==requested_cutoff}
                if not scheduled or scheduled!=observed:
                    raise ValueError("Completed week NFL stats/PBP incomplete: expected "+str(len(scheduled))+
                                     ", reconciled paired team records "+str(len(observed)))
                for g in current_schedule["games"]:
                    a,b=(team_key(t) for t in g["teams"])
                    if (more_pbp["opponents"].get((requested_cutoff,a))!=b or
                            more_pbp["opponents"].get((requested_cutoff,b))!=a):
                        raise ValueError("PBP opponent mismatch in verified completed week")
                shadow_pbp,shadow_source=more_pbp,more_source
                shadow_cutoff=requested_cutoff
            except Exception as error:
                gate["shadow_feed_warning"]=str(error)
        gate["game_first_actual_source_cutoff"]=shadow_cutoff
        (out/'week_completion.json').write_text(json.dumps(gate,indent=2))
        shadow_snapshot=analysis_snapshot(snapshot,{"completed_through_week":shadow_cutoff})
        # v2 can now use the later verified source cutoff without changing v6
        # or production baseline estimates. Retain provenance for both.
        if shadow_cutoff > int(workload["historical_cutoff_week"]) and week > shadow_cutoff:
            try:
                v2_input={**workload,"historical_cutoff_week":shadow_cutoff,
                          "game_environment":{**workload.get("game_environment",{}),"source":shadow_source}}
                v2_new=opportunity_v2_report(snapshot,forecast,v2_input,stats,shadow_pbp,schedule)
                v2_new["control_v6_cutoff_week"]=workload["historical_cutoff_week"]
                v2_validation_new=opportunity_v2_backtest(
                    shadow_snapshot,stats,shadow_pbp,
                    forecast["calibration"]["shrink"],forecast["calibration"]["recent"])
                v2,v2_validation=v2_new,v2_validation_new
                (out/'opportunity_v2_forecast.json').write_text(json.dumps(v2,indent=2))
                (out/'opportunity_v2_backtest.json').write_text(json.dumps(v2_validation,indent=2))
            except Exception as error:
                gate["v2_extended_cutoff_warning"]=str(error)
                (out/'week_completion.json').write_text(json.dumps(gate,indent=2))
        gf_validation=game_first_backtest(shadow_snapshot,stats,shadow_pbp,shadow_cutoff,
                                         forecast["calibration"]["shrink"],forecast["calibration"]["recent"])
        gf_validation["source_provenance"]={"player_stats":provenance,"pbp":shadow_source}
    except Exception as error:
        gf_validation={"status":"BLOCKED_GAME_FIRST_BACKTEST","reason":str(error),
                       "model_version":GAME_FIRST_VERSION,"promotion_eligible":False}
    try:
        gf=game_first_report(snapshot,forecast,workload,stats,shadow_pbp,schedule,
                             min(shadow_cutoff,week-1),gate)
        gf["source_provenance"]={"player_stats":provenance,"pbp":shadow_source}
        gf["forecast_cutoff_lag_weeks"]=max(0,week-1-min(shadow_cutoff,week-1))
    except Exception as error:
        gf={"status":"BLOCKED_GAME_FIRST_FORECAST","reason":str(error),
            "model_version":GAME_FIRST_VERSION,"promotion_eligible":False}
    (out/'game_first_forecast.json').write_text(json.dumps(gf,indent=2))
    (out/'game_first_backtest.json').write_text(json.dumps(gf_validation,indent=2))
    # Independent conditional-participation ablation. No injury-probability
    # claims, no production mean changes, no use of future injury labels.
    try:
        risk_index=participation_index(stats,snaps,shadow_pbp,shadow_cutoff)
        risk_cases=participation_cases(risk_index)
        risk_test=participation_backtest(shadow_snapshot,risk_index,risk_cases,shadow_cutoff)
        risk_test["source_provenance"]={"player_stats":provenance,"snap_counts":snap_source,"pbp":shadow_source}
        risk_cutoff=min(shadow_cutoff,week-1)
        risk_live_index=participation_index(stats,snaps,shadow_pbp,risk_cutoff)
        risk_live=participation_report(snapshot,forecast,schedule,risk_live_index,
                                       participation_cases(risk_live_index),injuries,risk_cutoff)
        risk_live["source_provenance"]={"player_stats":provenance,"snap_counts":snap_source,"pbp":shadow_source,
                                        "injury_reports":workload.get("injury_source")}
    except Exception as error:
        risk_test={"status":"BLOCKED_PARTICIPATION_BACKTEST","reason":str(error),
                   "model_version":PARTICIPATION_VERSION,"promotion_eligible":False}
        risk_live={"status":"BLOCKED_PARTICIPATION_FORECAST","reason":str(error),
                   "model_version":PARTICIPATION_VERSION,"promotion_eligible":False}
    (out/'participation_risk_backtest.json').write_text(json.dumps(risk_test,indent=2))
    (out/'participation_risk_forecast.json').write_text(json.dumps(risk_live,indent=2))
    # Position-specific D/ST and K point experiments fitted to actual league
    # scores. Use the identical historical cutoff for model and baseline.
    try:
        special_cutoff=min(shadow_cutoff,week-1)
        special_snapshot=analysis_snapshot(snapshot,{"completed_through_week":special_cutoff})
        special_rows,special_idx=special_training_rows(
            special_snapshot,shadow_pbp,special_cutoff,
            forecast["calibration"]["shrink"],forecast["calibration"]["recent"])
        special_test=special_backtest(special_rows)
        special_live=special_forecast(snapshot,forecast,schedule,shadow_pbp,
                                      special_rows,special_idx,special_cutoff,
                                      forecast["calibration"]["shrink"],forecast["calibration"]["recent"])
        for report in (special_test,special_live):
            report["source_provenance"]={"pbp":shadow_source,"snapshot_sha256":forecast.get("snapshot_sha256")}
    except Exception as error:
        special_test={"status":"BLOCKED_SPECIAL_TEAMS_BACKTEST","reason":str(error),
                      "model_version":SPECIAL_VERSION,"promotion_eligible":False}
        special_live={"status":"BLOCKED_SPECIAL_TEAMS_FORECAST","reason":str(error),
                      "model_version":SPECIAL_VERSION,"promotion_eligible":False}
    (out/'special_teams_backtest.json').write_text(json.dumps(special_test,indent=2))
    (out/'special_teams_forecast.json').write_text(json.dumps(special_live,indent=2))
    # Isolate marginal scoring uncertainty with common expected points.
    # Keep current roster semantics separate from reconciled history.
    try:
        distribution_cutoff=min(shadow_cutoff,week-1)
        distribution_snapshot=analysis_snapshot(snapshot,{"completed_through_week":distribution_cutoff})
        distribution_test=distribution_backtest(distribution_snapshot,distribution_cutoff,
            forecast["calibration"]["shrink"],forecast["calibration"]["recent"])
        distribution_live=distribution_forecast(snapshot,forecast,schedule,distribution_cutoff,
            forecast["calibration"]["shrink"],forecast["calibration"]["recent"],
            history_snapshot=distribution_snapshot)
        for report in (distribution_test,distribution_live):
            report["source_snapshot_sha256"]=forecast.get("snapshot_sha256")
    except Exception as error:
        distribution_test={"status":"BLOCKED_DISTRIBUTION_BACKTEST","reason":str(error),
                           "model_version":DISTRIBUTION_VERSION,"promotion_eligible":False}
        distribution_live={"status":"BLOCKED_DISTRIBUTION_FORECAST","reason":str(error),
                           "model_version":DISTRIBUTION_VERSION,"promotion_eligible":False}
    (out/'distribution_backtest.json').write_text(json.dumps(distribution_test,indent=2))
    (out/'distribution_forecast.json').write_text(json.dumps(distribution_live,indent=2))
    # Controlled signed-dependence and win-objective shadow.
    try:
        win_cutoff=min(shadow_cutoff,week-1)
        win_snapshot=analysis_snapshot(snapshot,{"completed_through_week":win_cutoff})
        win_test=win_backtest(win_snapshot,shadow_pbp,win_cutoff,
                              forecast["calibration"]["shrink"],forecast["calibration"]["recent"])
        win_live=win_forecast(snapshot,win_snapshot,forecast,schedule,shadow_pbp,win_cutoff,
                             forecast["calibration"]["shrink"],forecast["calibration"]["recent"])
        for report in (win_test,win_live):
            report["source_snapshot_sha256"]=forecast.get("snapshot_sha256")
            report["pbp_source"]=shadow_source
    except Exception as error:
        win_test={"status":"BLOCKED_WIN_BACKTEST","reason":str(error),"model_version":WIN_VERSION,"promotion_eligible":False}
        win_live={"status":"BLOCKED_WIN_FORECAST","reason":str(error),"model_version":WIN_VERSION,"promotion_eligible":False}
    (out/'matchup_win_backtest.json').write_text(json.dumps(win_test,indent=2))
    (out/'matchup_win_forecast.json').write_text(json.dumps(win_live,indent=2))
    # Conditional historical manager choices; independent from point scoring.
    try:
        manager_cutoff=min(shadow_cutoff,week-1)
        manager_snapshot=analysis_snapshot(snapshot,{"completed_through_week":manager_cutoff})
        manager_test,manager_cases,manager_idx,manager_previous=manager_backtest(
            manager_snapshot,manager_cutoff,forecast["calibration"]["shrink"],
            forecast["calibration"]["recent"],snapshot["League"][0]["exported_utc"])
        manager_live=manager_forecast(snapshot,manager_snapshot,forecast,schedule,
            manager_cases,manager_idx,manager_previous,manager_cutoff,
            forecast["calibration"]["shrink"],forecast["calibration"]["recent"])
        for report in (manager_test,manager_live):
            report["source_snapshot_sha256"]=forecast.get("snapshot_sha256")
    except Exception as error:
        manager_test={"status":"BLOCKED_MANAGER_BACKTEST","reason":str(error),"model_version":MANAGER_VERSION,"promotion_eligible":False}
        manager_live={"status":"BLOCKED_MANAGER_FORECAST","reason":str(error),"model_version":MANAGER_VERSION,"promotion_eligible":False}
    (out/'manager_behavior_backtest.json').write_text(json.dumps(manager_test,indent=2))
    (out/'manager_behavior_forecast.json').write_text(json.dumps(manager_live,indent=2))
    # Conditional transaction values, not actual roster mutations.
    try:
        transaction_cutoff=min(shadow_cutoff,week-1)
        transaction_snapshot=analysis_snapshot(snapshot,{"completed_through_week":transaction_cutoff})
        transaction_test=transaction_backtest(transaction_snapshot,stats,transaction_cutoff,
            forecast["calibration"]["shrink"],forecast["calibration"]["recent"])
    except Exception as error:
        transaction_test={"status":"BLOCKED_TRANSACTION_BACKTEST","reason":str(error),"model_version":TRANSACTION_VERSION,"promotion_eligible":False}
    try:
        transaction_live=transaction_report(snapshot,transaction_snapshot,forecast,schedule,stats,transaction_cutoff,
            forecast["calibration"]["shrink"],forecast["calibration"]["recent"])
    except Exception as error:
        transaction_live={"status":"BLOCKED_TRANSACTION_FORECAST","reason":str(error),"model_version":TRANSACTION_VERSION,"promotion_eligible":False}
    for report in (transaction_test,transaction_live):
        report["source_snapshot_sha256"]=forecast.get("snapshot_sha256")
        report["player_stats_source"]=locals().get("provenance")
    (out/'transaction_value_backtest.json').write_text(json.dumps(transaction_test,indent=2))
    (out/'transaction_value_forecast.json').write_text(json.dumps(transaction_live,indent=2))
    # Full league conditional season paths; no calibrated playoff claim.
    try:
        season_cutoff=min(shadow_cutoff,week-1)
        season_snapshot=analysis_snapshot(snapshot,{"completed_through_week":season_cutoff})
        season_test=season_replay(season_snapshot,shadow_pbp,season_cutoff,
            forecast["calibration"]["shrink"],forecast["calibration"]["recent"])
    except Exception as error:
        season_test={"status":"BLOCKED_SEASON_REPLAY","reason":str(error),"model_version":SEASON_VERSION,"promotion_eligible":False}
    try:
        if week>int(snapshot["League"][0]["regular_season_weeks"]):
            season_live={"status":"REGULAR_SEASON_COMPLETE_POSTSEASON_PATH_MODEL_NOT_VALIDATED","model_version":SEASON_VERSION,"promotion_eligible":False,"reason":"Use current verified pairings; do not reseed a completed regular season or simulate hypothetical future opponents."}
        else:
            season_live=season_report(snapshot,season_snapshot,forecast,schedule,stats,season_cutoff,
                forecast["calibration"]["shrink"],forecast["calibration"]["recent"],manager_live,transaction_live)
    except Exception as error:
        season_live={"status":"BLOCKED_SEASON_FORECAST","reason":str(error),"model_version":SEASON_VERSION,"promotion_eligible":False}
    for report in (season_test,season_live):
        report["source_snapshot_sha256"]=forecast.get("snapshot_sha256")
    (out/'season_simulation_backtest.json').write_text(json.dumps(season_test,indent=2))
    (out/'season_simulation_forecast.json').write_text(json.dumps(season_live,indent=2))
    # Separate retrospective decision replay from genuine prospective
    # validation. Never let this exploratory result promote a model.
    try:
        decision=decision_backtest(snapshot,stats,
                                   forecast['calibration']['shrink'],
                                   forecast['calibration']['recent'])
    except Exception as exc:
        decision={'status':'BLOCKED_RETROSPECTIVE_TEST',
                  'reason':str(exc),
                  'caution':'No retrospective improvement claim warranted'}
    (out/'decision_backtest.json').write_text(json.dumps(decision,indent=2))
    # Historical evaluation MUST use archived, immutable pregame forecasts.
    # If Actions artifacts are temporarily inaccessible, report pending
    # rather than retroactively fabricating a scorecard.
    try:
        prospective=prospective_report(analysis_snapshot(snapshot,gate),repo,token,
                                      int(os.getenv('GITHUB_RUN_ID') or 0))
        prospective['week_completion_gate']=gate
        prospective['raw_espn_current_week']=current
        prospective['fantasy_scores_provisional_until_espn_advances']=(
            int(gate["completed_through_week"])>=current)
    except Exception as exc:
        prospective={"status":"BLOCKED_ARCHIVE_ACCESS",
                     "reason":str(exc),
                     "note":"Prospective validation not available, no model promoted."}
    (out/'prospective_scorecard.json').write_text(json.dumps(prospective,indent=2))
    try:
        strict_score=strict_prospective_report(snapshot,repo,token,int(os.getenv('GITHUB_RUN_ID') or 0))
    except Exception as exc:
        strict_score={"status":"BLOCKED_STRICT_PROSPECTIVE","reason":str(exc),"promotion_eligible":False}
    (out/'prospective_integrated_scorecard.json').write_text(json.dumps(strict_score,indent=2))
    forecast["prospective_integrated"]={"status":strict_score["status"],"report_file":"prospective_integrated_scorecard.json","promotion_eligible":False}
    forecast['waiver_scouting']={
        'status':waiver_preview['status'],
        'report_file':'waiver_game_environment.json',
        'waiver_actions_taken':False}
    forecast['game_environment_backtest']={
        'status':env_validation["status"],
        'summary':env_validation.get("summary"),
        'report_file':'game_environment_backtest.json',
        'promotion_eligible':False}
    forecast['retrospective_lineup_test']={
        'status':decision["status"],'summary':decision.get('summary'),
        'report_file':'decision_backtest.json'}
    forecast['prospective_scorecard']={"status":prospective["status"],
                                     "report_file":"prospective_scorecard.json",
                                     "paired_players":prospective.get("paired_players"),
                                     "v2_paired_players":prospective.get("v2_paired_players"),
                                     "v2_mae":prospective.get("v2_mae"),
                                     "source_run_id":prospective.get("source_run_id")}
    forecast['opportunity_v2_shadow']={
        'status':v2['status'],
        'backtest_status':v2_validation['status'],
        'backtest_summary':v2_validation.get('summary'),
        'report_files':['opportunity_v2_forecast.json','opportunity_v2_backtest.json'],
        'applied_to_primary_model':False}
    forecast['game_first_shadow']={'status':gf['status'],'model_version':GAME_FIRST_VERSION,
                                    'backtest_status':gf_validation['status'],
                                    'completed_through_week':shadow_cutoff,
                                    'report_files':['game_first_forecast.json','game_first_backtest.json','week_completion.json'],
                                    'promotion_eligible':False}
    forecast['participation_risk_shadow']={'status':risk_live['status'],'backtest_status':risk_test['status'],
        'model_version':PARTICIPATION_VERSION,'report_files':['participation_risk_forecast.json','participation_risk_backtest.json'],
        'promotion_eligible':False}
    forecast['special_teams_shadow']={'status':special_live['status'],'backtest_status':special_test['status'],
        'model_version':SPECIAL_VERSION,'report_files':['special_teams_forecast.json','special_teams_backtest.json'],
        'promotion_eligible':False}
    forecast['distribution_shadow']={'status':distribution_live['status'],'backtest_status':distribution_test['status'],
        'model_version':DISTRIBUTION_VERSION,'report_files':['distribution_forecast.json','distribution_backtest.json'],
        'promotion_eligible':False}
    forecast['matchup_win_shadow']={'status':win_live['status'],'backtest_status':win_test['status'],
        'model_version':WIN_VERSION,'report_files':['matchup_win_forecast.json','matchup_win_backtest.json'],
        'promotion_eligible':False}
    forecast['manager_behavior_shadow']={'status':manager_live['status'],'backtest_status':manager_test['status'],
        'model_version':MANAGER_VERSION,'report_files':['manager_behavior_forecast.json','manager_behavior_backtest.json'],
        'promotion_eligible':False}
    forecast['transaction_value_shadow']={'status':transaction_live['status'],'backtest_status':transaction_test['status'],
        'model_version':TRANSACTION_VERSION,'report_files':['transaction_value_forecast.json','transaction_value_backtest.json'],
        'promotion_eligible':False}
    forecast['season_simulation_shadow']={'status':season_live['status'],'backtest_status':season_test['status'],
        'model_version':SEASON_VERSION,'report_files':['season_simulation_forecast.json','season_simulation_backtest.json'],
        'promotion_eligible':False}
    try:
        espn_frozen=capture_espn(snapshot,forecast,schedule)
    except Exception as error:
        espn_frozen={"status":"BLOCKED_ESPN_CAPTURE","reason":str(error)}
    try:
        blend=blend_forecast(forecast,v2,gf,schedule)
    except Exception as error:
        blend={"status":"BLOCKED_BLEND_FORECAST","reason":str(error)}
    audit_result=integrated_audit(forecast,gf_validation,prospective,risk_test,special_test,
                                 distribution_test,win_test,manager_test,transaction_test,season_test)
    for filename,obj in (("integrated_audit.json",audit_result),("espn_pregame.json",espn_frozen),("blend_forecast.json",blend)):
        (out/filename).write_text(json.dumps(obj,indent=2))
    forecast['integrated_audit']={"status":audit_result["status"],"report_file":"integrated_audit.json",
                                  "blend_status":blend["status"],"espn_capture_status":espn_frozen["status"],
                                  "promotion_eligible":False}
    forecast['production_model_version']='v5-lagged-ppr-control'
    forecast['workload_shadow']={
        'status':workload['status'],
        'backtest':workload.get('backtest'),
        'your_lineup':(workload.get('your_team') or {}).get('best'),
        'data_source':(workload.get('source') or {}).get('url'),
        'reason':workload.get('reason'),
        'game_environment':(workload.get('game_environment') or {}).get('status'),
        'report_file':'workload_forecast.json'}
    (out/'forecast.json').write_text(json.dumps(forecast,indent=2))
    return {'run_id':info['workflow_run'],'week':week,
            'result':forecast['status'],'validation':validation['status'],
            'workload':workload['status'],
            'prospective':prospective['status'],
            'decision_backtest':decision['status'],
            'game_environment':(workload.get('game_environment') or {}).get('status'),
            'game_environment_backtest':env_validation['status'],
            'opportunity_v2':v2['status'],
            'opportunity_v2_backtest':v2_validation['status'],
            'game_first':gf['status'],'game_first_backtest':gf_validation['status'],
            'week_completion':gate['status'],'game_first_cutoff':shadow_cutoff,
            'participation_risk':risk_live['status'],'participation_risk_backtest':risk_test['status'],
            'special_teams':special_live['status'],'special_teams_backtest':special_test['status'],
            'distributions':distribution_live['status'],'distribution_backtest':distribution_test['status'],
            'matchup_win':win_live['status'],'matchup_win_backtest':win_test['status'],
            'manager_behavior':manager_live['status'],'manager_behavior_backtest':manager_test['status'],
            'transaction_value':transaction_live['status'],'transaction_value_backtest':transaction_test['status'],
            'season_simulation':season_live['status'],'season_simulation_backtest':season_test['status'],
            'waiver_scouting':waiver_preview['status'],
            'user_lineup_status':forecast['all_rosters'][1]['status']}


def main():
    import os,argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--week',type=int);parser.add_argument('--output-dir',default='forecast_output')
    args=parser.parse_args()
    token=os.getenv('GH_TOKEN') or os.getenv('GITHUB_TOKEN')
    if not token:raise SystemExit('GH_TOKEN or GITHUB_TOKEN required')
    try:
        result=run(os.getenv('GITHUB_REPOSITORY','Autocratic-Association-of-Autism/AAA-Fantasy'),
                   token,int(os.getenv('EXPORT_RUN_ID') or 0),args.output_dir,args.week)
        print(json.dumps(result))
    except Exception as e:
        Path(args.output_dir).mkdir(exist_ok=True,parents=True)
        reason={'status':'BLOCKED_INPUT_OR_DATA_ERROR','error':str(e),
                'caution':'No legal lineup recommendation should be issued from this run.'}
        (Path(args.output_dir)/'blocked.json').write_text(json.dumps(reason,indent=2))
        print(json.dumps(reason),file=sys.stderr)
        raise

if __name__=='__main__':main()
