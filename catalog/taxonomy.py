"""Categories, their defining / supporting / descriptive parameters, and the classification rules.

The seed below is the starting taxonomy. It is copied to reel_catalog/taxonomy.json on first
run; after that the JSON file is the source of truth, so categories the engine proposes (and
approvals made in the workbook's Category Master sheet) persist across restarts.
"""
from __future__ import annotations

import copy
import re
from typing import Any

APPROVED, PROPOSED = "Approved", "Proposed"

# Parameters that describe a reel but never decide its category on their own.
DESCRIPTIVE_PARAMETERS = ["Visual Aesthetic", "Mood", "Colour Palette", "Setting (indoor/outdoor)",
                          "Camera style", "Lighting", "Music / audio vibe"]


def _c(category: str, sub: str, description: str, defining: list[str], supporting: list[str],
       descriptive: list[str]) -> dict[str, Any]:
    return {"category": category, "subcategory": sub, "description": description,
            "defining": defining, "supporting": supporting, "descriptive": descriptive,
            "status": APPROVED, "source": "Seed taxonomy", "added": ""}


SEED: list[dict[str, Any]] = [
    # Fashion & Ethnic
    _c("Fashion & Ethnic", "Indian Traditional",
       "Classic Indian garments worn in a traditional or heritage way (saree, lehenga, kurta with dupatta).",
       ["saree", "lehenga", "traditional indian wear", "dupatta", "kurta", "salwar"],
       ["jewellery", "festive theme", "heritage setting", "mehendi", "bindi"],
       ["warm palette", "graceful", "elegant"]),
    _c("Fashion & Ethnic", "Ethnic Wear",
       "Ethnic or Indo-western clothing presented as a fashion collection, styling or brand showcase.",
       ["ethnic clothing", "indo western outfit", "anarkali", "sherwani", "ethnic collection", "traditional styling"],
       ["accessories", "occasion styling", "embroidery", "model showcase", "fabric drape"],
       ["studio look", "editorial", "soft lighting"]),
    _c("Fashion & Ethnic", "Bridal Fashion",
       "Bride or groom attire and bridal styling sold as fashion; the wedding outfit is the product. The wedding itself is an Occasion tag.",
       ["bride", "bridal lehenga", "bridal wear", "wedding attire", "bridal jewellery"],
       ["wedding venue", "mehendi", "wedding rituals", "heavy jewellery", "veil"],
       ["opulent", "romantic", "festive"]),
    _c("Fashion & Ethnic", "Jewellery & Accessories",
       "Jewellery or accessories as the subject: necklaces, earrings, bangles, rings, maang tikka, bridal or temple "
       "jewellery, watches and bags shown as products, collections or styling close-ups.",
       ["jewellery", "jewelry", "necklace", "earrings", "bangles", "bracelet", "maang tikka", "pendant",
        "gold jewellery", "silver jewellery", "jewellery collection", "accessory", "watch", "luxury watch", "handbag"],
       ["close-up", "product showcase", "model wearing jewellery", "bridal jewellery", "gemstone", "metal",
        "hand model", "packaging", "sparkle"],
       ["sparkling", "opulent", "elegant"]),
    _c("Fashion & Ethnic", "Modern Fashion",
       "Western or contemporary clothing, menswear and womenswear styling, streetwear and lookbooks.",
       ["western wear", "contemporary outfit", "streetwear", "dress", "suit", "lookbook"],
       ["runway", "accessories", "sneakers", "outfit transition"],
       ["urban", "minimal", "editorial"]),
    # Beauty & Personal Care
    _c("Beauty & Personal Care", "Perfumes",
       "Fragrance products: perfume or cologne bottles, scent stories and fragrance campaigns.",
       ["perfume bottle", "fragrance", "perfume", "cologne", "scent"],
       ["premium packaging", "product showcase", "brand name", "spray shot", "notes of scent"],
       ["moody", "sensual", "cinematic"]),
    _c("Beauty & Personal Care", "Skincare",
       "Skincare products and routines: serums, creams, cleansers, sunscreen.",
       ["skincare", "serum", "moisturizer", "cleanser", "sunscreen", "skin routine"],
       ["dewy skin close-up", "texture swatch", "dermatology claims", "product showcase"],
       ["clean", "fresh", "bright"]),
    _c("Beauty & Personal Care", "Makeup",
       "Cosmetics and makeup looks: application, tutorials, product swatches.",
       ["makeup", "cosmetics", "lipstick", "foundation", "eyeshadow", "makeup application"],
       ["brush", "swatch", "before after", "beauty close-up"],
       ["glam", "bold colour", "soft glow"]),
    _c("Beauty & Personal Care", "Grooming",
       "Men's and personal grooming: shaving, beard, hair care and styling (stays in Beauty, not Health & Wellness).",
       ["grooming", "shaving", "beard", "hair care", "trimmer", "hair styling"],
       ["barber", "grooming product", "mirror routine"],
       ["masculine", "clean", "sharp"]),
    # Real Estate
    _c("Real Estate", "Flats & Apartments",
       "Apartments and flats for sale or rent: towers, sample flats, BHK layouts, society amenities.",
       ["apartment", "flat", "residential tower", "bhk", "sample flat", "high rise residential"],
       ["modular kitchen", "balcony", "clubhouse", "amenities", "project branding", "floor plan"],
       ["contemporary", "aspirational", "bright"]),
    _c("Real Estate", "Villas",
       "Independent villas and villa communities; luxury villas stay here with a Luxury theme tag.",
       ["villa", "villa community", "bungalow", "independent property"],
       ["private pool", "swimming pool", "garden", "landscaping", "premium interiors", "gated community"],
       ["luxury", "cinematic", "serene"]),
    _c("Real Estate", "Luxury Properties",
       "High-end property that is not a villa: penthouses, luxury residences, branded or sea-facing homes.",
       ["penthouse", "luxury residence", "luxury property", "premium property", "branded residence"],
       ["skyline view", "infinity pool", "premium interiors", "concierge", "sea view"],
       ["opulent", "sophisticated", "premium"]),
    _c("Real Estate", "Independent Houses",
       "Standalone houses, row houses and duplexes on their own plot (not a villa project).",
       ["independent house", "row house", "duplex", "house for sale", "plot"],
       ["parking", "terrace", "front yard"],
       ["homely", "practical"]),
    _c("Real Estate", "Commercial Properties",
       "Offices, retail, showrooms, co-working and other commercial spaces for sale or lease.",
       ["office space", "commercial building", "retail space", "showroom", "co-working", "commercial property"],
       ["business district", "lobby", "leasing", "it park"],
       ["corporate", "modern"]),
    # Home & Architecture
    _c("Home & Architecture", "Modern Interiors",
       "Contemporary interior design of homes where the design itself (not a sale) is the subject.",
       ["interior design", "contemporary interior", "living room design", "modern interior"],
       ["minimal furniture", "neutral palette", "modular furniture", "lighting design"],
       ["minimal", "clean", "contemporary"]),
    _c("Home & Architecture", "Luxury Interiors",
       "Premium interiors: marble, designer furniture, statement lighting, opulent finishes.",
       ["luxury interior", "premium materials", "marble", "designer furniture", "opulent interior"],
       ["chandelier", "gold accents", "statement lighting", "custom millwork"],
       ["opulent", "sophisticated", "warm lighting"]),
    _c("Home & Architecture", "Home Decor",
       "Decor items and styling a space: decor products, DIY, room makeovers.",
       ["home decor", "decor items", "room styling", "room makeover", "diy decor"],
       ["cushions", "plants", "wall art", "candles"],
       ["cozy", "warm", "aesthetic"]),
    _c("Home & Architecture", "Architecture",
       "Buildings and structures as design: facades, skylines, landmark or notable architecture.",
       ["architecture", "building facade", "skyscraper", "skyline", "landmark building", "structure"],
       ["aerial view", "exterior", "urban setting", "glass facade"],
       ["monumental", "geometric", "cinematic"]),
    _c("Home & Architecture", "Landscaping",
       "Gardens, lawns and designed outdoor spaces as the subject.",
       ["landscaping", "garden design", "landscaped garden", "lawn", "outdoor living space"],
       ["water feature", "pathway", "pergola", "plants"],
       ["green", "serene", "natural"]),
    # Automotive & Mobility
    _c("Automotive & Mobility", "Cars & EVs",
       "Cars and electric vehicles being sold or launched: car launches, model reveals, EVs, test drives, dealerships.",
       ["car", "suv", "sedan", "hatchback", "electric vehicle", "ev", "car launch", "luxury car", "supercar"],
       ["test drive", "dealership", "showroom", "charging station", "dashboard", "car interior", "road shot"],
       ["sleek", "dynamic", "premium"]),
    _c("Automotive & Mobility", "Two-Wheelers",
       "Motorcycles, scooters and e-bikes being sold or launched.",
       ["motorcycle", "bike", "scooter", "two wheeler", "electric scooter", "e-bike"],
       ["helmet", "riding shot", "mileage", "dealership"],
       ["energetic", "adventurous"]),
    _c("Automotive & Mobility", "Auto Accessories",
       "Products for vehicles: tyres, car care, helmets, seat covers, dash cams, lubricants.",
       ["tyre", "car care", "helmet", "seat cover", "dash cam", "engine oil", "car accessory"],
       ["product showcase", "installation", "garage"],
       ["practical", "rugged"]),
    # Technology & Gadgets
    _c("Technology & Gadgets", "Smartphones",
       "Mobile phones and tablets: launches, features, camera tests, unboxings.",
       ["smartphone", "phone", "mobile phone", "iphone", "android", "tablet", "phone launch"],
       ["camera test", "display", "battery", "unboxing", "specs on screen"],
       ["sleek", "futuristic", "minimal"]),
    _c("Technology & Gadgets", "Audio & Wearables",
       "Earbuds, headphones, speakers, smartwatches and fitness bands.",
       ["earbuds", "headphones", "speaker", "smartwatch", "fitness band", "wearable"],
       ["sound waves", "noise cancellation", "battery life", "product showcase"],
       ["energetic", "sleek"]),
    _c("Technology & Gadgets", "Laptops & Home Tech",
       "Laptops, TVs, appliances and smart-home devices.",
       ["laptop", "computer", "television", "tv", "smart home", "appliance", "air conditioner", "refrigerator", "washing machine"],
       ["setup", "screen", "remote", "feature demo"],
       ["clean", "modern"]),
    # Food & Beverage
    _c("Food & Beverage", "Packaged Food",
       "Packaged and branded food products: snacks, staples, sweets, ready-to-eat.",
       ["packaged food", "snack", "chips", "biscuit", "chocolate", "sweets", "ready to eat", "food brand"],
       ["pack shot", "product showcase", "taste reaction", "ingredients"],
       ["appetising", "playful", "warm"]),
    _c("Food & Beverage", "Beverages",
       "Drinks: soft drinks, juices, tea, coffee, energy drinks and alcoholic beverages.",
       ["beverage", "drink", "soft drink", "juice", "tea", "coffee", "energy drink", "beer", "whisky", "wine"],
       ["pouring shot", "bottle", "can", "glass", "ice"],
       ["refreshing", "chilled", "vibrant"]),
    _c("Food & Beverage", "Restaurants & Cafés",
       "Restaurants, cafés, cloud kitchens and food delivery promoting their place or menu.",
       ["restaurant", "cafe", "dining", "menu", "food delivery", "cloud kitchen", "bar"],
       ["chef", "plating", "ambience", "dining table", "location tag"],
       ["cozy", "warm", "lively"]),
    _c("Food & Beverage", "Recipes & Cooking",
       "Cooking and recipe content where the dish or the recipe is the subject.",
       ["recipe", "cooking", "dish", "home cooking", "baking"],
       ["ingredients", "kitchen", "step by step", "pan", "oven"],
       ["homely", "appetising"]),
    # Travel & Hospitality
    _c("Travel & Hospitality", "Destinations",
       "Places to visit: cities, nature, tourist spots and travel vlogs promoting a destination.",
       ["travel", "destination", "tourist place", "city tour", "journey", "travel vlog"],
       ["aerial view", "local culture", "landmarks", "location tag", "itinerary"],
       ["adventurous", "wanderlust", "scenic"]),
    _c("Travel & Hospitality", "Hotels & Resorts",
       "Hotels, resorts, homestays and stays: rooms, pools, amenities and bookings.",
       ["hotel", "resort", "homestay", "villa stay", "room tour", "staycation"],
       ["pool", "spa", "breakfast", "check in", "suite", "booking"],
       ["luxurious", "relaxing", "serene"]),
    _c("Travel & Hospitality", "Experiences & Tours",
       "Bookable experiences: tours, cruises, adventure activities, yacht and private travel.",
       ["tour package", "cruise", "adventure activity", "safari", "trek", "yacht", "private jet", "experience"],
       ["guide", "group", "booking", "itinerary"],
       ["thrilling", "aspirational"]),
    # Health & Wellness
    _c("Health & Wellness", "Fitness",
       "Gyms, workouts, sports gear for training and fitness programmes.",
       ["gym", "workout", "fitness", "exercise", "yoga", "fitness program", "gym equipment"],
       ["trainer", "dumbbell", "treadmill", "sportswear", "transformation"],
       ["energetic", "motivating"]),
    _c("Health & Wellness", "Nutrition & Supplements",
       "Supplements, protein, vitamins and health foods sold for nutrition.",
       ["protein powder", "supplement", "vitamin", "nutrition", "health drink", "diet"],
       ["scoop", "shaker", "nutrition label", "pack shot"],
       ["clean", "active"]),
    _c("Health & Wellness", "Healthcare & Pharma",
       "Hospitals, clinics, doctors, medicines, diagnostics and other care services.",
       ["hospital", "clinic", "doctor", "medicine", "pharmacy", "diagnostic", "healthcare"],
       ["patient", "stethoscope", "lab", "prescription"],
       ["trustworthy", "calm", "clean"]),
    # Kids & Toys (added 2026-12-11 at the reviewer's request)
    _c("Kids & Toys", "Toys",
       "Toys and games sold for children: toy cars and vehicles, dolls, plush toys, building sets, ride-ons, "
       "board games and kids' gadgets. A toy car is a toy, not Automotive.",
       ["toy", "toy car", "toy vehicle", "remote control car", "doll", "plush toy", "soft toy", "building blocks",
        "lego", "action figure", "board game", "ride-on toy", "puzzle"],
       ["child playing", "kids", "playroom", "toy packaging", "unboxing", "miniature"],
       ["playful", "colourful", "bright"]),
    _c("Kids & Toys", "Kids Clothing",
       "Clothing and footwear made for babies and children, including kids' ethnic and party wear. Adult "
       "fashion stays in Fashion & Ethnic.",
       ["kids clothing", "kidswear", "baby clothes", "children's wear", "kids ethnic wear", "kids dress",
        "school uniform", "kids footwear", "onesie"],
       ["child model", "kids", "playful styling", "family outfit"],
       ["cute", "colourful", "soft light"]),
    # Other
    _c("Other", "No Product",
       "Reels that advertise no product or service: wedding films, event coverage, personal vlogs, memes, "
       "news or sports clips without a brand being sold.",
       ["no product", "wedding film", "event coverage", "personal vlog", "meme"],
       ["guests", "stage", "celebration", "candid"],
       ["emotional", "festive", "candid"]),
]

RULES: list[tuple[str, str]] = [
    ("R1 The product decides",
     "The category is the product or service being advertised (clothes, flats, a phone, a drink), decided from the "
     "main subject and the defining parameters. Visual aesthetic, mood, colour palette and setting are descriptive: "
     "they never decide the category on their own."),
    ("R2 Defining before supporting",
     "A category needs at least one of its defining parameters to be visible or stated (on-screen text, speech, "
     "product). Supporting parameters only strengthen a choice between categories that already have a defining match."),
    ("R3 One primary category",
     "Every reel gets exactly one primary category and one subcategory. Other relevant themes go in Supporting Tags, "
     "never as a second category."),
    ("R4 Selling vs designing a space",
     "If the reel sells or rents a property (project name, price, BHK, location, contact, site visit) it is Real Estate. "
     "If it shows design, decor or a building without a sale, it is Home & Architecture."),
    ("R5 Villa vs luxury property",
     "A villa or bungalow goes to Real Estate > Villas even when luxurious; add Luxury as a tag. Luxury Properties is for "
     "high-end homes that are not villas (penthouses, luxury apartments, branded residences)."),
    ("R6 Indian Traditional vs Ethnic Wear vs Bridal",
     "Bridal Fashion when a bride/groom or wedding attire is the subject. Indian Traditional when classic garments "
     "(saree, lehenga, kurta) are worn in a traditional or heritage way. Ethnic Wear when ethnic or Indo-western "
     "clothing is shown as a collection, styling or brand showcase. Jewellery & Accessories when the jewellery or "
     "accessory itself is the subject (product, collection, or a close-up that emphasises it) rather than the outfit."),
    ("R7 Product beats person",
     "When a product is showcased (perfume bottle, skincare jar), the product category wins over the model's outfit "
     "or setting. A fragrance story with a person still counts as Perfumes if the product or brand is the point."),
    ("R8 Occasion is a tag, not a category",
     "Diwali, weddings, Holi, Eid, Christmas and other occasions never decide the category: a Diwali ad for clothes is "
     "Fashion, a Diwali ad for flats is Real Estate. The occasion goes in the Occasion tag. A reel that sells no product "
     "or service (a wedding film, event coverage, a personal vlog) is Other > No Product."),
    ("R9 Format is a tag, not a category",
     "Hauls, unboxings, tutorials, reviews, walkthroughs and lookbooks are formats: they go in the Format tag and the "
     "category comes from the product shown (a phone unboxing is Technology & Gadgets > Smartphones)."),
    ("R10b Kids & Toys",
     "Toys and games (toy cars, dolls, plush toys, building sets, ride-ons) are Kids & Toys > Toys, never Automotive "
     "or Technology. Clothing made for children is Kids & Toys > Kids Clothing; adult clothing stays in Fashion & Ethnic. "
     "A child simply appearing in a reel does not make it Kids & Toys: the product decides (R1)."),
    ("R10 Beauty vs Health",
     "Skincare, makeup, fragrance and grooming stay in Beauty & Personal Care. Health & Wellness is only for fitness, "
     "nutrition and supplements, and healthcare or pharma."),
    ("R11 No assumptions",
     "Only use what is visible, written on screen or said in the audio. Unknown details stay blank; never infer a "
     "product, property type or brand that is not shown."),
    ("R12 Suggest, don't force",
     "If no approved category has a defining match, the engine proposes a new category (status Proposed) instead of "
     "forcing a wrong one. Proposed categories need approval in Category Master before they count as approved."),
    ("R13 Confidence and review",
     "Confidence is the engine's certainty (0-100%) adjusted by a rule check that counts defining (x3) and supporting "
     "(x1) parameter matches. Below 65%, a proposed category, or a rule check that disagrees, sets Processing Status "
     "to Needs Review."),
    ("R14 Manual corrections win",
     "Values typed in the yellow Manual columns of Master Reel Database override the engine and are kept on every "
     "update. Publish State may also be corrected there."),
]

OVERLAPS: list[tuple[str, str, str]] = [
    ("Real Estate > Villas", "Real Estate > Luxury Properties", "Villa / bungalow present -> Villas (tag Luxury); otherwise Luxury Properties."),
    ("Real Estate > *", "Home & Architecture > *", "Sale or rent signals present -> Real Estate; design-only -> Home & Architecture."),
    ("Home & Architecture > Modern Interiors", "Home & Architecture > Luxury Interiors", "Premium materials (marble, designer pieces, chandeliers) are defining for Luxury Interiors."),
    ("Fashion & Ethnic > Indian Traditional", "Fashion & Ethnic > Ethnic Wear", "Traditional wear in a traditional way -> Indian Traditional; collection or styling showcase -> Ethnic Wear."),
    ("Fashion & Ethnic > *", "Other > No Product", "An outfit or jewellery being sold -> Fashion (wedding/festival is the Occasion tag); a wedding or event film selling nothing -> Other."),
    ("Beauty & Personal Care > *", "Health & Wellness > *", "Skincare, makeup, fragrance, grooming -> Beauty; fitness, nutrition, pharma -> Health."),
    ("Automotive > Cars & EVs", "Fashion > Jewellery & Accessories", "A car being shown or sold -> Automotive; a watch or bag -> Jewellery & Accessories, even when luxurious."),
    ("Automotive & Mobility > Cars & EVs", "Kids & Toys > Toys", "A real car -> Automotive; a toy, miniature or remote-control car -> Toys."),
    ("Fashion & Ethnic > *", "Kids & Toys > Kids Clothing", "Clothes made for children -> Kids Clothing; adult clothes -> Fashion, even with a child in the frame."),
    ("Real Estate > Villas", "Travel & Hospitality > Hotels & Resorts", "A villa for sale -> Real Estate; a villa or resort to stay in -> Hotels & Resorts."),
    ("Beauty > Perfumes", "Fashion > Modern Fashion", "Fragrance product or brand is the point -> Perfumes, even with a styled model."),
    ("Home & Architecture > Architecture", "Travel & Hospitality > Destinations", "A building or skyline as design -> Architecture; a place to visit -> Travel."),
]


# Categories retired by a taxonomy revision: (category, subcategory) -> where their reels go now.
# Revision 4 (2026-12-11): added Kids & Toys (Toys, Kids Clothing); the proposed Toys & Games > Toy Vehicles moved there.
REVISION_NOTES = {
    3: "Added Automotive, Technology, Food & Beverage, Travel & Hospitality, Health & Wellness, Other; "
       "retired Lifestyle & Experiences; occasion and format are now tags",
    4: "Added Kids & Toys (Toys, Kids Clothing); the proposed Toys & Games > Toy Vehicles now goes to Kids & Toys > Toys",
}
TAXONOMY_REVISION = 4
RETIRED: dict[tuple[str, str], str] = {
    ("Lifestyle & Experiences", "Travel"): "Travel & Hospitality",
    ("Lifestyle & Experiences", "Food & Dining"): "Food & Beverage",
    ("Lifestyle & Experiences", "Luxury Lifestyle"): "the product category (cars -> Automotive, watches -> Jewellery & Accessories, stays -> Travel & Hospitality)",
    ("Toys & Games", "Toy Vehicles"): "Kids & Toys > Toys",
    ("Lifestyle & Experiences", "Events & Celebrations"): "the product category, with the event as an Occasion tag (Other > No Product when nothing is sold)",
}

# Seed categories whose wording changed in the revision: refreshed in saved taxonomies too.
REFRESHED = {("Fashion & Ethnic", "Bridal Fashion"), ("Fashion & Ethnic", "Jewellery & Accessories"),
             ("Beauty & Personal Care", "Grooming")}

OCCASIONS = ["Diwali", "Wedding", "Holi", "Eid", "Christmas", "Navratri", "Durga Puja", "Ganesh Chaturthi", "Raksha Bandhan",
             "Karwa Chauth", "Onam", "Pongal", "Valentine's Day", "Mother's Day", "New Year", "Independence Day",
             "Birthday", "Anniversary", "Sale"]
FORMATS = ["Product Showcase", "Haul", "Unboxing", "Tutorial", "Review", "Testimonial", "Walkthrough", "Lookbook",
           "Brand Film", "Behind The Scenes", "Comparison", "Launch", "Vlog"]


def clean_tags(values: Any, known: list[str]) -> list[str]:
    """Normalise model output to tidy tags, using the known spelling when one matches."""
    if isinstance(values, str):
        values = [v for v in re.split(r"[,;/]", values)]
    lookup = {norm(k): k for k in known}
    out: list[str] = []
    for v in values or []:
        n = norm(str(v))
        if not n or n in ("none", "n a", "na", "unknown", "not shown", "no occasion"):
            continue
        tag = lookup.get(n) or next((k for kn, k in lookup.items() if kn and (kn in n.split() or kn == n)), None) \
            or str(v).strip().title()
        if tag not in out:
            out.append(tag)
    return out[:4]


def seed() -> list[dict[str, Any]]:
    return copy.deepcopy(SEED)


def key(category: str, sub: str) -> str:
    return f"{norm(category)}|{norm(sub)}"


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


_STOP = {"and", "the", "with", "for", "of", "a", "an", "in", "on", "or", "to"}


def tokens(text: str) -> set[str]:
    out = set()
    for w in norm(text).split():
        if w in _STOP or len(w) < 2:
            continue
        out.add(w[:-1] if len(w) > 4 and w.endswith("s") else w)
    return out


def phrase_in(phrase: str, haystack: set[str]) -> bool:
    words = tokens(phrase)
    return bool(words) and words <= haystack
