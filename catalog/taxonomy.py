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
       "Bride or groom attire and bridal styling; the wedding outfit is the subject.",
       ["bride", "bridal lehenga", "bridal wear", "wedding attire", "bridal jewellery"],
       ["wedding venue", "mehendi", "wedding rituals", "heavy jewellery", "veil"],
       ["opulent", "romantic", "festive"]),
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
       "Men's and personal grooming: shaving, beard, hair care and styling.",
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
    # Lifestyle & Experiences
    _c("Lifestyle & Experiences", "Travel",
       "Destinations, journeys, city and nature tours, places to visit.",
       ["travel", "destination", "tourist place", "city tour", "journey", "travel vlog"],
       ["aerial view", "local culture", "hotel", "landmarks", "location tag"],
       ["adventurous", "wanderlust", "scenic"]),
    _c("Lifestyle & Experiences", "Food & Dining",
       "Food, dishes, cooking, restaurants and cafes.",
       ["food", "dish", "cooking", "restaurant", "cafe", "recipe"],
       ["plating", "chef", "menu", "dining table"],
       ["appetising", "warm", "cozy"]),
    _c("Lifestyle & Experiences", "Luxury Lifestyle",
       "High-end living: supercars, yachts, private jets, luxury watches and experiences.",
       ["luxury car", "supercar", "yacht", "private jet", "luxury watch", "luxury lifestyle"],
       ["designer brands", "five star hotel", "champagne"],
       ["aspirational", "glamorous"]),
    _c("Lifestyle & Experiences", "Events & Celebrations",
       "Weddings as events, festivals, parties, concerts and event decor.",
       ["wedding event", "festival", "celebration", "party", "concert", "event decor"],
       ["guests", "stage", "lights", "rituals", "fireworks"],
       ["festive", "joyful", "energetic"]),
]

RULES: list[tuple[str, str]] = [
    ("R1 Main subject first",
     "Decide the category from the main subject and the defining parameters. Visual aesthetic, mood, colour "
     "palette and setting are descriptive: they never decide the category on their own."),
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
     "clothing is shown as a collection, styling or brand showcase."),
    ("R7 Product beats person",
     "When a product is showcased (perfume bottle, skincare jar), the product category wins over the model's outfit "
     "or setting. A fragrance story with a person still counts as Perfumes if the product or brand is the point."),
    ("R8 Events vs fashion",
     "A wedding or festival filmed as an event is Lifestyle > Events & Celebrations; if the outfit is the subject it is "
     "Fashion & Ethnic."),
    ("R9 No assumptions",
     "Only use what is visible, written on screen or said in the audio. Unknown details stay blank; never infer a "
     "product, property type or brand that is not shown."),
    ("R10 Suggest, don't force",
     "If no approved category has a defining match, the engine proposes a new category (status Proposed) instead of "
     "forcing a wrong one. Proposed categories need approval in Category Master before they count as approved."),
    ("R11 Confidence and review",
     "Confidence is the engine's certainty (0-100%) adjusted by a rule check that counts defining (x3) and supporting "
     "(x1) parameter matches. Below 65%, a proposed category, or a rule check that disagrees, sets Processing Status "
     "to Needs Review."),
    ("R12 Manual corrections win",
     "Values typed in the yellow Manual columns of Master Reel Database override the engine and are kept on every "
     "update. Upload Status may also be corrected there."),
]

OVERLAPS: list[tuple[str, str, str]] = [
    ("Real Estate > Villas", "Real Estate > Luxury Properties", "Villa / bungalow present -> Villas (tag Luxury); otherwise Luxury Properties."),
    ("Real Estate > *", "Home & Architecture > *", "Sale or rent signals present -> Real Estate; design-only -> Home & Architecture."),
    ("Home & Architecture > Modern Interiors", "Home & Architecture > Luxury Interiors", "Premium materials (marble, designer pieces, chandeliers) are defining for Luxury Interiors."),
    ("Fashion & Ethnic > Indian Traditional", "Fashion & Ethnic > Ethnic Wear", "Traditional wear in a traditional way -> Indian Traditional; collection or styling showcase -> Ethnic Wear."),
    ("Fashion & Ethnic > *", "Lifestyle > Events & Celebrations", "Outfit is the subject -> Fashion; the event is the subject -> Events."),
    ("Beauty > Perfumes", "Fashion > Modern Fashion", "Fragrance product or brand is the point -> Perfumes, even with a styled model."),
    ("Home & Architecture > Architecture", "Lifestyle > Travel", "A building or skyline as design -> Architecture; a place to visit -> Travel."),
]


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
