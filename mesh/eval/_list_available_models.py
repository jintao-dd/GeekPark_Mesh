"""列出当前 DB 中可用的模型清单。"""
from app import db
from app.model_settings import list_models

con = db.connect()
try:
    models = list_models(con)
    for m in models:
        print(m)
finally:
    con.close()
