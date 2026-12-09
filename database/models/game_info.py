from peewee import SQL, AutoField, CharField, IntegerField, TextField
from playhouse.postgres_ext import BinaryJSONField

from database.models.base import BaseModel


class GameInfo(BaseModel):
    """Общая информация об игре."""
    id = AutoField()
    title = CharField(unique=True)
    slug = CharField(unique=True)
    finish = BinaryJSONField()  # keys: REQ - "text", "link"
    description = TextField(default="", constraints=[SQL("DEFAULT ''")])
    max_players = IntegerField(null=True)

    def __str__(self):
        """<title>"""
        return f"{self.title}"
