from api.discovery import SEEDS

def test_seed_count():
    assert len(SEEDS) == 10
    assert sum(map(len, SEEDS.values())) == 100

def test_unique_queries():
    queries = [q.casefold() for group in SEEDS.values() for q in group]
    assert len(set(queries)) == len(queries)
