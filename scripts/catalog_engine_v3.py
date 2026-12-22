"""Bounded local catalog expansion. Uses existing API and its safeguards."""
import argparse
import hashlib
import json
import time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import psutil
from pymongo import MongoClient
from api.config import settings
from scripts.catalog_engine import SEEDS, save

EXTRA = {
    "dairy": "toned milk|full cream milk|cow milk|buffalo milk|lactose free milk|skimmed milk|milk powder|condensed milk|lassi|buttermilk|flavoured milk|greek yogurt|hung curd|cheese slices|mozzarella|cheddar|cream cheese|whipping cream|fresh cream|salted butter|unsalted butter|tofu",
    "grains": "basmati rice|brown rice|sona masoori rice|idli rice|ponni rice|wheat flour|multigrain atta|ragi flour|jowar flour|bajra flour|maida|suji|corn flour|rice flour|toor dal|moong dal|masoor dal|urad dal|chana dal|rajma|kabuli chana|black chana|whole moong|soy chunks|quinoa|millet|dalia|vermicelli|macaroni|spaghetti",
    "cooking": "mustard oil|sunflower oil|groundnut oil|olive oil|rice bran oil|sesame oil|coconut oil|soybean oil|jaggery|brown sugar|rock salt|black salt|turmeric|cumin|coriander powder|red chilli powder|garam masala|black pepper|cardamom|cloves|cinnamon|hing|ajwain|fennel|fenugreek|mustard seeds|biryani masala|chole masala|sambar powder|pickle|papad|vinegar|soy sauce|ketchup|mayonnaise|pasta sauce|chilli sauce|ginger garlic paste",
    "produce": "mango|grapes|papaya|pineapple|watermelon|muskmelon|guava|pear|kiwi|pomegranate|strawberry|blueberry|avocado|coconut|sweet potato|capsicum|broccoli|cauliflower|cabbage|beans|peas|beetroot|radish|mushroom|ginger|garlic|green chilli|coriander leaves|mint leaves|lettuce|spring onion|okra|brinjal|bottle gourd|pumpkin|zucchini",
    "snacks": "cookies|cream biscuits|digestive biscuits|crackers|rusk|khakhra|bhujia|mixture|roasted chana|makhana|peanuts|cashews|almonds|walnuts|pistachios|raisins|dates|trail mix|granola|muesli|corn flakes|choco flakes|protein bar|dark chocolate|wafer|candy|chewing gum|nachos|tortilla chips|banana chips|potato chips|instant noodles|cup noodles|instant soup|ready to eat|frozen paratha|frozen peas|frozen corn|french fries|ice cream|kulfi|cake|muffin|brownie|burger buns|pav|whole wheat bread|peanut butter|jam|honey",
    "drinks": "green tea|black tea|masala tea|instant coffee|ground coffee|cold coffee|orange juice|apple juice|mango juice|coconut water|sparkling water|mineral water|soda|cola|lemon drink|energy drink|sports drink|electrolyte drink|hot chocolate|milkshake",
    "personal": "hair oil|conditioner|hair serum|hair mask|hair gel|hair colour|face cream|moisturizer|sunscreen|lip balm|face scrub|face serum|face mask|body lotion|talcum powder|perfume|roll on|shaving cream|razor|aftershave|toothbrush|mouthwash|dental floss|sanitary pads|cotton buds|wet wipes|baby wipes|baby shampoo|baby lotion|diapers|hand sanitizer|bath sponge",
    "household": "washing powder|liquid detergent|fabric conditioner|stain remover|dishwash liquid|dishwash bar|scrub pad|glass cleaner|surface cleaner|disinfectant|bathroom cleaner|air freshener|mosquito repellent|paper towels|napkins|aluminium foil|cling film|baking paper|zip bags|food container|water bottle|mop|broom|dustpan|cleaning cloth|sponge|laundry brush|shoe polish|batteries|light bulb|extension board",
    "pet": "dog food|cat food|dog treats|cat treats|cat litter|pet shampoo",
    "brands": "amul milk|amul cheese|mother dairy milk|mother dairy curd|country delight milk|nestle milk|nestle coffee|britannia biscuits|britannia bread|parle biscuits|sunfeast biscuits|oreo biscuits|lays chips|bingo chips|haldiram namkeen|balaji wafers|maggi noodles|yippee noodles|aashirvaad atta|fortune oil|saffola oil|tata salt|tata tea|red label tea|nescafe coffee|bru coffee|dawat rice|india gate rice|mdh masala|everest masala|catch spices|mtr ready to eat|knorr soup|kissan jam|del monte pasta|veeba sauce|hersheys chocolate|cadbury chocolate|dove shampoo|dove soap|lux soap|lifebuoy soap|pears soap|colgate toothpaste|sensodyne toothpaste|oral b toothbrush|pantene shampoo|head and shoulders shampoo|clinic plus shampoo|tresemme shampoo|nivea lotion|vaseline lotion|ponds face wash|garnier face wash|himalaya face wash|lakme sunscreen|surf excel detergent|ariel detergent|tide detergent|rin detergent|vim dishwash|lizol floor cleaner|harpic toilet cleaner|comfort fabric conditioner|good knight repellent|hit repellent|pampers diapers|huggies diapers|whisper pads|stayfree pads|pedigree dog food|whiskas cat food",
}

def seeds():
    seen = set()
    for category, queries in list(SEEDS.items()) + [(k, v.split("|")) for k, v in EXTRA.items()]:
        for query in queries:
            if query not in seen:
                seen.add(query)
                yield category, query

def run(a):
    if settings.production_mode or not settings.mongodb_uri:
        raise RuntimeError("Configured non-production environment required")
    scope = hashlib.sha256((settings.mongodb_uri + "|" + settings.mongodb_database).encode()).hexdigest()[:16]
    path = Path("data") / f"catalog-v3-{scope}-{a.platform}-122001.json"
    old = Path("data") / f"catalog-v2-{a.platform}-122001.json"
    with MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=10000) as client:
        db = client[settings.mongodb_database]
        def count():
            return db.platform_listings.count_documents({"platform": a.platform})
        def storage():
            s = db.command("dbStats")
            return int(s.get("storageSize", 0)) + int(s.get("indexSize", 0))
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"completed": [], "baseline": count()}
        if a.import_v2 and old.exists() and not path.exists():
            state["completed"] = json.loads(old.read_text(encoding="utf-8"))["completed"]
        save(path, state)
        print(json.dumps({"current": count(), "target": a.target, "seed_count": len(list(seeds())), "completed": len(state["completed"])}), flush=True)
        requests = 0
        for category, query in seeds():
            if count() >= a.target:
                return "TARGET_REACHED"
            if query in state["completed"]:
                continue
            if requests >= a.max_queries:
                return "BATCH_COMPLETE"
            if storage() >= a.storage_limit_mib * 1024 * 1024:
                return "STORAGE_LIMIT"
            config = db.system_configs.find_one({"_id": "collection_engine"}) or {}
            ram_limit = min(80, float(config.get("ram_threshold", 80)))
            cpu_limit = min(75, float(config.get("cpu_threshold", 75)))
            if config.get("enabled") is False:
                return "COLLECTION_DISABLED"
            if psutil.virtual_memory().percent >= ram_limit or psutil.cpu_percent(interval=0.5) >= cpu_limit:
                return "LOAD_PAUSED"
            before = count()
            payload = {"query": query, "pin": "122001", "lat": 28.46, "lon": 77.06, "platforms": [a.platform]}
            req = Request("http://127.0.0.1:8085/search", data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST")
            print(json.dumps({"category": category, "query": query, "status": "STARTING"}), flush=True)
            requests += 1
            try:
                with urlopen(req, timeout=180) as response:
                    data = json.load(response)
            except HTTPError as exc:
                print(json.dumps({"http_status": exc.code, "retry_after": exc.headers.get("Retry-After")}), flush=True)
                return "HTTP_STOP"
            except (OSError, ValueError) as exc:
                print(type(exc).__name__, flush=True)
                return "REQUEST_STOP"
            status = next((s["status"] for s in data.get("platform_statuses", []) if s["platform"] == a.platform), "UNKNOWN")
            after = count()
            print(json.dumps({"query": query, "status": status, "before": before, "after": after, "cached": data.get("cached")}), flush=True)
            if status not in ("SUCCESS", "EMPTY_OR_UNAVAILABLE"):
                return "PLATFORM_STOP"
            state["completed"].append(query)
            state["last_count"] = after
            save(path, state)
            if after >= a.target:
                return "TARGET_REACHED"
            time.sleep(a.delay)
        return "SEED_LIST_EXHAUSTED"

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--platform", choices=["zepto", "blinkit", "flipkart"], required=True)
    p.add_argument("--target", type=int, default=5000)
    p.add_argument("--max-queries", type=int, default=20)
    p.add_argument("--storage-limit-mib", type=int, required=True)
    p.add_argument("--delay", type=int, default=30)
    p.add_argument("--import-v2", action="store_true", help="Reuse old checkpoint only for the same database")
    a = p.parse_args()
    if not (1 <= a.target <= 5000 and 1 <= a.max_queries <= 100 and a.storage_limit_mib > 0 and a.delay >= 25):
        p.error("Invalid bounds")
    print(run(a), flush=True)
