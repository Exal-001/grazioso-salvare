from pymongo import MongoClient
from bson.objectid import ObjectId

class AnimalShelter(object):
    """MODEL: Data Access Object for MongoDB aac collection."""

    def __init__(self, username=None, password=None):
        """Initialize the MongoClient to access the MongoDB 'aac' database."""
        self.client = MongoClient('mongodb://localhost:27017')
        self.database = self.client['aac']

    def create(self, data):
        """Insert a document. Returns True if successful."""
        if data is not None:
            try:
                self.database.animals.insert_one(data)
                return True
            except Exception as e:
                print(f"Insert error: {e}")
                return False
        return False

    def read(self, query=None):
        """Query documents. Returns results as a list."""
        try:
            # Evaluates the cursor into a list for the Dashboard table
            cursor = self.database.animals.find(query or {})
            return list(cursor)
        except Exception as e:
            print(f"Read error: {e}")
            return []

    def update(self, query, new_data):
        """Update documents. Returns count of modified records."""
        if query is not None:
            result = self.database.animals.update_many(query, {"$set": new_data})
            return result.modified_count
        return 0

    def delete(self, query):
        """Delete documents. Returns count of deleted records."""
        if query is not None:
            result = self.database.animals.delete_many(query)
            return result.deleted_count
        return 0