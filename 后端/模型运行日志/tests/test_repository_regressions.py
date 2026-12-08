import importlib.util
from pathlib import Path
from sqlalchemy import event
from traffic_predictor.paths import default_csv
from traffic_predictor.repositories import SQLRepository
import pandas as pd

def test_csv_path_finds_project_root():
    root=Path(__file__).resolve().parents[3]
    assert default_csv(root/'后端/交通预测程序/交通预测程序') == (root/'traffic_training_data/traffic_observations.csv').resolve()

def test_bulk_sql_append_uses_conflict_handling_not_per_row_select(tmp_path):
    repo=SQLRepository('sqlite:///'+str(tmp_path/'source.sqlite3'));repo.initialize_schema()
    rows=pd.DataFrame({'road_name':['A']*3,'direction':['N']*3,
        'timestamp':['2026-12-03T08:00:00+08:00','2026-12-03T08:05:00+08:00','2026-12-03T08:10:00+08:00'],'speed_kmh':[0,20,None]})
    queries=[]
    event.listen(repo.engine,'before_cursor_execute',lambda conn,cursor,statement,parameters,context,many:queries.append(statement))
    try:
        assert repo.append_new(rows)==3
        changed=rows.copy();changed['speed_kmh']=99
        assert repo.append_new(changed)==0
        assert not [s for s in queries if s.lstrip().upper().startswith('SELECT') and 'traffic_observations' in s]
        history=repo.history('A','N','2026-12-03T08:00:00+08:00','2026-12-03T08:10:00+08:00')
        assert history.iloc[0].speed_kmh==0
        assert history.iloc[1].speed_kmh==20
        assert pd.isna(history.iloc[2].speed_kmh)
    finally:repo.close()
