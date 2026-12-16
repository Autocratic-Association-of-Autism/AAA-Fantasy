import unittest
from aaa_engine.postseason import calendar_phase, actual_pairings, opponent_for_week

class PostseasonTests(unittest.TestCase):
    def test_calendar(self):
        self.assertEqual(calendar_phase(14,14),"REGULAR_SEASON")
        self.assertEqual(calendar_phase(15,14),"POSTSEASON")
        self.assertEqual(calendar_phase(17,14),"POSTSEASON")
        with self.assertRaises(ValueError):calendar_phase(19,14)
    def test_observed_pair_and_bye(self):
        boxes=[{"week":15,"home_team_id":1,"away_team_id":2,"home_team":"A","away_team":"B","matchup_type":"LOSERS_BRACKET"},
               {"week":15,"home_team_id":3,"away_team_id":"","home_team":"C","away_team":""}]
        pair,bye,missing=actual_pairings(boxes,15,[1,2,3,4])
        self.assertEqual(bye,[3]);self.assertEqual(missing,[4])
        snap={"League":[{"current_week":15,"regular_season_weeks":14,"postseason_bye_team_ids":bye}],"Season_Schedule":pair}
        self.assertEqual(opponent_for_week(snap,15,1),2)
        self.assertEqual(opponent_for_week(snap,15,2),1)
        self.assertIsNone(opponent_for_week(snap,15,3))
        with self.assertRaises(ValueError):opponent_for_week(snap,15,4)
        with self.assertRaises(ValueError):opponent_for_week(snap,16,1)
        with self.assertRaises(ValueError):actual_pairings(boxes+boxes,15,[1,2,3,4])
    def test_regular(self):
        snap={"League":[{"current_week":14,"regular_season_weeks":14}],"Season_Schedule":[{"week":14,"team_a_id":1,"team_b_id":2}]}
        self.assertEqual(opponent_for_week(snap,14,1),2)
if __name__=="__main__":unittest.main()
