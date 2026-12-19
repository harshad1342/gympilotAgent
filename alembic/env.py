import sys,os
sys.path.insert(0,os.path.dirname(os.path.dirname(__file__)))
from alembic import context
import app as A   # importing app registers all models (incl. extras)
with A.engine.connect() as c:
    context.configure(connection=c,target_metadata=A.Base.metadata)
    with context.begin_transaction():context.run_migrations()
