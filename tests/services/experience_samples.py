"""Invented posts and passages, each with what a person would read in it.

A demand is written as its years ("5", "3-5", "0.5") followed by r for required, p for preferred
or u for unknown. The last value is the figure that decides, or what the post is when none does.
"""

from typing import Final, Literal

UNCLEAR: Final = "unclear"
NONE_STATED: Final = "none_stated"

type Sample = tuple[str, str, float | Literal["unclear", "none_stated"]]


def _none(*texts: str) -> tuple[Sample, ...]:
    return tuple((text, "", NONE_STATED) for text in texts)


def _unclear(*texts: str) -> tuple[Sample, ...]:
    return tuple((text, "", UNCLEAR) for text in texts)


FORMS: tuple[Sample, ...] = (
    ("5+ years of experience", "5u", UNCLEAR),
    ("3-5 years", "", UNCLEAR),
    ("3 to 5 yrs", "", UNCLEAR),
    ("at least two years", "", UNCLEAR),
    ("minimum of 4 years' experience", "4r", 4),
    ("a minimum 7 years", "", UNCLEAR),
    ("over 10 years", "", UNCLEAR),
    ("Experience: 2 - 4 Years", "2-4r", 2),
    ("6+ yrs exp", "6u", UNCLEAR),
    ("0-1 years", "", UNCLEAR),
    ("Freshers", "0r", 0),
    ("Freshers can apply for this post.", "0r", 0),
    ("No experience required, full training is given.", "0r", 0),
    ("No prior experience needed.", "0r", 0),
    ("Previous experience is not necessary for this role.", "0r", 0),
    ("one year", "", UNCLEAR),
    ("You must have at least one year of bar work.", "1r", 1),
    ("Requires a year's experience in a commercial kitchen.", "1r", 1),
    ("Minimum\u00a03\u00a0years\u00a0of\u00a0experience required", "3r", 3),
    ("3\u20135 years of experience required", "3-5r", 3),
    ("3\u20145 years of experience required", "3-5r", 3),
    ("3\u22125 years of experience required", "3-5r", 3),
    ("Must have 2\u20113 years\u2019 experience.", "2-3r", 2),
    ("Experience required: 1.5 to 3 years", "1.5-3r", 1.5),
    ("Minimum 6 months experience as a delivery rider.", "0.5r", 0.5),
    ("At least 18 months' experience in a call centre is essential.", "1.5r", 1.5),
    ("Total Experience - 8 to 12 Yrs", "8-12r", 8),
    ("Work Experience: Minimum 3 Years", "3r", 3),
    ("Exp: 4+ yrs", "4r", 4),
    ("Years of experience: 5", "5r", 5),
    ("Minimum years of experience required: 3", "3r", 3),
    ("You need two (2) years of forklift experience.", "2r", 2),
    ("We require five (5) or more years of experience.", "5r", 5),
    ("Candidates must have 7 years or more of audit experience.", "7r", 7),
    ("Between 4 and 6 years of experience is required.", "4-6r", 4),
    ("5 plus years of experience is mandatory.", "5r", 5),
    ("Up to 2 years of experience required.", "0-2u", UNCLEAR),
    ("We need someone with 4+ YOE.", "4r", 4),
    ("Looking for a welder with 3 years on the job.", "3r", 3),
    ("You have 8+ years building distributed systems.", "8r", 8),
)

TRADES: tuple[Sample, ...] = (
    (
        "Requirements\n- RN licence\n- 2 years of acute care nursing experience\n- BLS",
        "2r",
        2,
    ),
    ("Staff Nurse. Minimum 1 year post qualification experience in ICU.", "1r", 1),
    ("The ward sister needs at least 3 years' nursing experience.", "3r", 3),
    ("What you'll need\n- Journeyman card\n- 4+ years as a commercial electrician", "4r", 4),
    ("Electricians: you must have 5 years on industrial sites.", "5r", 5),
    ("Teaching experience of at least 2 years is required.", "2r", 2),
    ("Qualifications:\n- B.Ed.\n- 3 years of classroom teaching", "3r", 3),
    ("Applicants should have a minimum of 5 years teaching secondary maths.", "5r", 5),
    ("HGV driver wanted. You will need 2 years driving experience and a clean licence.", "2r", 2),
    ("Requirements\n- At least 3 years driving a rigid lorry", "3r", 3),
    ("Licence held for at least 2 years.", "", UNCLEAR),
    ("Eligibility: 25 years of age and 3 years of commercial driving.", "3r", 3),
    ("Accounts Executive | Experience: 3-6 Years | Tally, GST", "3-6r", 3),
    ("CA with 2-4 years of post qualification experience.", "2-4u", UNCLEAR),
    ("Qualified accountant, ideally with 3 years in practice.", "3p", NONE_STATED),
    ("Head chef: you will bring 6+ years in fine dining kitchens.", "6r", 6),
    ("Line cook. 1+ year of cooking experience preferred.", "1p", NONE_STATED),
    ("Sales Executive - 0 to 2 years of experience in field sales.", "0-2u", UNCLEAR),
    ("We are looking for 5+ years of B2B SaaS sales experience.", "5r", 5),
    ("Must have 3+ years of quota-carrying sales experience.", "3r", 3),
    ("Requirements:\n5+ years of software engineering\n3+ years with Kubernetes", "5r 3r", 5),
    ("Minimum Qualifications\n- 3+ years Python\n- 2+ years AWS", "", UNCLEAR),
    ("Plumber needed with four years' experience in domestic work.", "4r", 4),
    ("Cleaners: experience not required, we train you.", "0r", 0),
    ("Security guard. Freshers and experienced candidates may apply.", "0r", 0),
    ("Pharmacist with minimum two years in retail pharmacy.", "2r", 2),
    ("Our salon requires stylists with 2 years behind the chair.", "2r", 2),
    ("You've spent 7+ years designing consumer products.", "7r", 7),
    ("Site manager: 10+ years' experience in residential construction is essential.", "10r", 10),
    ("Warehouse operative - no experience necessary.", "0r", 0),
)

PREFERENCE: tuple[Sample, ...] = (
    ("5+ years of experience required.", "5r", 5),
    ("5+ years of experience preferred.", "5p", NONE_STATED),
    ("Preferably 5+ years of experience.", "5p", NONE_STATED),
    ("5+ years of experience, preferred.", "5p", NONE_STATED),
    ("5 years of experience (preferred)", "5p", NONE_STATED),
    ("3 years of experience is a plus.", "3p", NONE_STATED),
    ("2+ years in a startup would be a bonus.", "2p", NONE_STATED),
    (
        "Requirements\n- A valid permit\n\nNice to have\n- 3+ years of Go experience",
        "3p",
        NONE_STATED,
    ),
    (
        "Requirements\n- A valid permit\n\n"
        "Preferred qualifications:\n- 5 years of management experience",
        "5p",
        NONE_STATED,
    ),
    (
        "Requirements\n- A valid permit\n\nBonus points\n- 2 years working with Terraform",
        "2p",
        NONE_STATED,
    ),
    (
        "Requirements\n- A valid permit\n\nGood to have:\n4+ years of experience in fintech",
        "4p",
        NONE_STATED,
    ),
    ("Desirable\n- At least 2 years in a care home", "2u", UNCLEAR),
    (
        "What you'll need\n- 4 years of experience in logistics\n\n"
        "Nice to have\n- 8 years of experience with SAP",
        "4r 8p",
        4,
    ),
    (
        "Basic Qualifications\n- 3+ years of Java experience\n\n"
        "Preferred Qualifications\n- 6+ years of Java experience",
        "3r 6p",
        3,
    ),
    ("3+ years of experience, preferably in healthcare. This is required.", "3u", UNCLEAR),
    ("3+ years of experience required, preferably in healthcare.", "3r", 3),
    ("Minimum 2 years of experience; 5 years preferred.", "2r 5p", 2),
    ("5 years of experience is preferred but not required.", "5p", NONE_STATED),
    ("Ideally you have 4+ years of experience.", "4p", NONE_STATED),
    ("Requirements\n- 6 years of experience\n\nBenefits\n- 25 days holiday", "6r", 6),
    ("About the role\nThe work suits people with 3 years of experience.", "3u", UNCLEAR),
    ("Who you are\n- 5+ years of product design experience", "5r", 5),
    ("Skills and experience\n- 2 years of bookkeeping experience", "2r", 2),
    ("Requirements\n\nExperience\n- 3 to 5 years in procurement", "3-5r", 3),
    ("Qualifications\n\nExperience:\n2-4 years", "2-4r", 2),
)

SEVERAL: tuple[Sample, ...] = (
    (
        "Requirements:\n- 8+ years of software engineering experience\n"
        "- 3+ years of experience with Kubernetes",
        "8r 3r",
        8,
    ),
    (
        "You have at least 5 years of experience in finance, including 2 years of "
        "experience managing a team.",
        "5r 2r",
        5,
    ),
    ("Required: BS and 5 years, or MS and 3 years, or PhD.", "", UNCLEAR),
    ("Requirements\n- 6 years with a Bachelor's degree or 4 years with a Master's", "6r 4r", 4),
    (
        "Requirements\nBachelor's degree and 5 years of experience\nOR\n"
        "Master's degree and 2 years of experience",
        "5r 2r",
        2,
    ),
    ("You must have 3 years with a degree, or 6 years without one.", "3r 6r", 3),
    ("Requirements\n- Senior: 5+ years of experience\n- Staff: 8+ years of experience", "5r 8r", 5),
    ("We require for the senior level 6 years of experience.", "6r", 6),
    (
        "Requirements\n- 5+ years of experience in sales or marketing\n"
        "- 2+ years of management experience",
        "5r 2r",
        5,
    ),
    (
        "Requirements\n- 7 years of experience in audit or tax, and 3 years of experience "
        "leading teams",
        "7r 3r",
        7,
    ),
    ("Freshers or candidates with up to 2 years of experience are welcome to apply.", "0r 0-2u", 0),
    (
        "Requirements\n- 4+ years of experience\n\nNice to have\n- 10+ years of experience",
        "4r 10p",
        4,
    ),
)

NOT_EXPERIENCE: tuple[Sample, ...] = (
    *_none(
        "Founded 10 years ago, we make garden furniture.",
        "Our 15 years of experience serving customers sets us apart.",
        "A 4-year degree in any subject.",
        "A 4 year degree is required.",
        "Applicants must be at least 21 years of age.",
        "Drivers must be 25 years old.",
        "Employed 2019-2021 projects are described below.",
        "Salary $60,000 per year plus bonus.",
        "We have over 20 years of experience in roofing.",
        "For 40 years our family has been baking bread.",
        "A two-year apprenticeship programme with day release.",
        "Twenty days of leave each year.",
        "We buy fresher produce than anyone else.",
        "Nous demandons 5 ans d'exp\u00e9rience en comptabilit\u00e9.",
        "Wir erwarten mindestens 3 Jahre Berufserfahrung.",
        "Se requieren 2 a\u00f1os de experiencia en ventas.",
        "Experience the difference our service makes.",
        "Earn 45,000 a year, experience the outdoors.",
    ),
    *_unclear(
        "Over the past 5 years we grew from two people to sixty.",
        "The company has 5 years of runway.",
        "401(k) vesting over 4 years.",
        "You must be 18 years or older.",
        "This is a contract for 2 years.",
        "2 year fixed-term contract.",
        "Within your first 2 years you will run your own shop.",
        "Join a team with 100+ years of combined experience.",
        "We have won the award 3 years in a row.",
        "Pay rises after 2 years of service.",
        "Benefits\n- Sabbatical after 5 years\n- 10 years service award",
        "With over 30 years of experience, Harbor Lane Foods supplies cafes across the region.",
        "Celebrating 25 years in business.",
        "Our founders bring 18 years of industry experience.",
        "Every 3 years we review our pension scheme.",
        "5 years warranty on all parts we fit.",
        "In the next 5 years we plan to open ten clinics.",
        "The visa is valid for 3 years.",
        "No freshers please.",
        "Freshers need not apply.",
        "Several years of experience would help.",
    ),
    ("Brightwell has 12 years of experience in home care.", "", UNCLEAR),
)

SECOND_STYLE: tuple[Sample, ...] = (
    ("Key Skills: Tally ERP\nExperience Range : 1 - 3 yrs\nSalary: 2.5 LPA", "1-3r", 1),
    ("Job Type: Full-time\nExperience: Minimum 2 years\nSchedule: Day shift", "2r", 2),
    (
        "Hey there! If you've been fixing boilers for five years or more, "
        "we want to hear from you.",
        "",
        UNCLEAR,
    ),
    (
        "So, what are we after? Someone who's run a busy front desk for at least 3 years.",
        "",
        UNCLEAR,
    ),
    ("THE IDEAL PERSON\n• 2+ yrs in a dental practice\n• Calm under pressure", "2r", 2),
    ("WHAT YOU'LL NEED\n* 4 years' solid bench joinery\n* Own hand tools", "", UNCLEAR),
    ("Our paralegals need no less than 2 years in conveyancing.", "2r", 2),
    ("Anyone with 3 years of lab work behind them should apply.", "3r", 3),
    ("You'll have spent the best part of a decade in kitchens.", "", UNCLEAR),
    ("We've been fitting kitchens for 22 years and we're still family run.", "", UNCLEAR),
    ("As a business with 60 years of heritage, we know what good service looks like.", "", UNCLEAR),
    ("The role comes with a 3 year training plan and a mentor.", "", UNCLEAR),
    ("After 12 months you'll be eligible for our share scheme.", "", UNCLEAR),
    ("Fixed term: 18 months. Hybrid working.", "", UNCLEAR),
    ("Applicants must have held a full UK driving licence for a minimum of 2 years.", "", UNCLEAR),
    ("Must have the right to work and 5 years of address history.", "", UNCLEAR),
    ("5 years background checks are carried out for all staff.", "", UNCLEAR),
    ("Children aged 2-5 years attend our nursery.", "", NONE_STATED),
    ("You will care for residents over 65 years of age.", "", NONE_STATED),
    ("Our average tenure is 7 years.", "", UNCLEAR),
    ("Qualifications\n- 3+ years in demand generation\n- 1+ year managing paid media", "3r 1r", 3),
    ("Must haves: 6+ years of backend development, 2+ years of Rust.", "6r 2r", 6),
    (
        "Requirements\n- A valid permit\n\nPluses:\n- 3+ years at a high-growth startup",
        "3p",
        NONE_STATED,
    ),
    ("It would be lovely if you had two years' experience with young children.", "2p", NONE_STATED),
    (
        "2 to 4 years of experience in a similar position would be advantageous.",
        "2-4p",
        NONE_STATED,
    ),
    (
        "Minimum Experience - 10 years in oil and gas, of which 4 years in a supervisory role.",
        "10r 4r",
        10,
    ),
    ("Entry level. 0 - 1 Year Experience. Immediate joiners preferred.", "0-1u", UNCLEAR),
    ("Both freshers and experienced candidates are welcome.", "0r", 0),
    ("This opening is not for freshers.", "", UNCLEAR),
    ("No experience? No problem! We train every new starter.", "0r", 0),
    ("Level I: 1+ years of experience\nLevel II: 3+ years of experience", "1u 3u", UNCLEAR),
    ("Requirements\n- 7 years of experience (5 with a relevant master's degree)", "7r", 7),
    (
        "We are hiring a sous chef who brings at least four years of fine dining experience.",
        "4r",
        4,
    ),
    ("Ten years of experience leading crews is essential.", "10r", 10),
    (
        "The successful applicant will possess a minimum of three (3) years' "
        "supervisory experience.",
        "3r",
        3,
    ),
    ("Experience\n3+ years preferred", "3p", NONE_STATED),
    ("Do you have 2 years of retail experience? Then read on.", "2r", 2),
    (
        "Requirements:\nAt least 1.5 years of experience in data entry\nTyping speed of 40 wpm",
        "1.5r",
        1.5,
    ),
    ("Total years of experience required - 6 to 9", "6-9r", 6),
    ("At Kestrel Labs you'll join people with 15+ years of experience in imaging.", "", UNCLEAR),
)

HEADINGS: tuple[Sample, ...] = (
    ("What we need\n- 3 years of stock control experience", "3r", 3),
    ("You may be a good fit if you:\n- Bring 5 years of grant writing experience", "5r", 5),
    (
        "Requirements\n- A valid permit\n\n"
        "Strong candidates may also have:\n- 2 years of rigging experience",
        "2p",
        NONE_STATED,
    ),
)

TRAPS: tuple[Sample, ...] = (
    *_none(
        "Age: 21 - 35 years",
    ),
    *_unclear(
        "Requirements\n- Over 18 years",
        "Requirements\n- 2 years left on your visa",
        "Sick pay: 2 years service required",
        "In 5 years, you could be running your own branch.",
        "You have the chance to earn your licence in 2 years.",
    ),
)

COMPANY_YEARS: tuple[Sample, ...] = (
    (
        "Building on more than 30 years of glazing experience, Ambervale seeks to hire a fitter.",
        "",
        UNCLEAR,
    ),
    (
        "Requirements\nBuilding on over 30 years of brewing experience, Ambervale seeks to grow.",
        "",
        UNCLEAR,
    ),
    (
        "Requirements\nThanks to 40 years of dairy experience, Ambervale is seeking new growers.",
        "",
        UNCLEAR,
    ),
    ("Drawing on 12 years of survey experience, Ambervale plans a second office.", "", UNCLEAR),
    ("Requirements\nBacked by 25 years of experience in freight, the firm delivers.", "", UNCLEAR),
    ("Requirements\n- 20+ years of experience in treasury leadership", "", UNCLEAR),
    ("You will need at least 20 years of experience in surgery.", "20r", 20),
    ("We are looking for a director with 25 years of experience in ports.", "25r", 25),
    ("Minimum 20 years of experience in aviation safety is required.", "20r", 20),
    ("Building on your 5 years of kitchen experience, you will lead a section.", "5u", UNCLEAR),
    ("With 5+ years of experience, the successful candidate will own the budget.", "5u", UNCLEAR),
)

WISHES_ABOUT_THE_FIELD: tuple[Sample, ...] = (
    ("Have 5+ years of experience building kiosks, ideally in retail", "5u", UNCLEAR),
    ("Requirements\n- 5+ years of experience building bridges ideally in steel", "5r", 5),
    ("Requirements\n- 5+ years of rigging experience; splicing experience is preferred", "5r", 5),
    (
        "Requirements\n- 5+ years of experience in catering with hotel experience preferred",
        "5u",
        UNCLEAR,
    ),
    ("Requirements\n- 4 years of field experience and a Master's degree preferred", "4u", UNCLEAR),
    (
        "Requirements\n- 10+ years as a surveyor, preferably with a mix of field and office work",
        "10r",
        10,
    ),
    ("Requirements\n- Ideally 5 years of catering experience", "5p", NONE_STATED),
    ("1-2 years of dispatch experience is preferred", "1-2p", NONE_STATED),
    ("1+ year preferred", "1p", NONE_STATED),
    ("Requirements\n- 3 years of experience managing depots is preferred", "3p", NONE_STATED),
)

HEADING_FAMILIES: tuple[Sample, ...] = (
    ("What we require\n- 4 years of milling experience", "4r", 4),
    ("Skills we're looking for\n- 4 years of milling experience", "4r", 4),
    ("Your expertise\n- 4 years of milling experience", "4r", 4),
    ("Ideal candidates will have\n- 4 years of milling experience", "4r", 4),
    ("We expect you to have:\n- 4 years of milling experience", "4r", 4),
    ("What skills do I need?\n- 4 years of milling experience", "4r", 4),
    ("What you (will) need\n- 4 years of milling experience", "4r", 4),
    ("You bring to Ambervale:\n- 4 years of milling experience", "4r", 4),
    ("You have…\n- 4 years of milling experience", "4r", 4),
    ("What you will bring to the table\n- 4 years of milling experience", "4r", 4),
    ("This role requires\n- 4 years of milling experience", "4r", 4),
    ("On day one we will expect you to have\n- 4 years of milling experience", "4r", 4),
    ("At a minimum, you have…\n- 4 years of milling experience", "4r", 4),
    ("Our ideal baker will have\n- 4 years of milling experience", "4r", 4),
    ("We're looking for someone who has\n- 4 years of milling experience", "4r", 4),
    ("Candidate profile\n- 4 years of milling experience", "4r", 4),
    ("Who you might be\n- 4 years of milling experience", "4r", 4),
    (
        "Requirements\n- A valid permit\n\n"
        "Strong candidates may also\n- 4 years of milling experience",
        "4p",
        NONE_STATED,
    ),
    (
        "Requirements\n- Own tools\nYou might thrive in this role if you\n- have 4 "
        "years of milling experience",
        "4u",
        UNCLEAR,
    ),
    ("You should apply if you\n- have 4 years of milling experience", "4u", UNCLEAR),
    ("What you'll get access to\n- 4 years of funded study", "", UNCLEAR),
    ("Requirements\nIs this you?\n- 4 years of milling experience", "4r", 4),
)

YEARS_UNNAMED: tuple[Sample, ...] = (
    ("What we expect\n7+ years in sales engineering, presales or consulting", "7r", 7),
    ("Your expertise\n- 5+ years administrating business systems", "5r", 5),
    ("What you bring\n- 10+ years in data center operations", "10r", 10),
    ("Bring 7+ years of customer-facing delivery leadership", "7u", UNCLEAR),
    ("You've spent 2+ years doing field repairs", "2r", 2),
    ("Deep track record (10+ years) in harbour logistics", "10u", UNCLEAR),
    ("What we require\n- Senior grasp of pricing (typically 10+ years)", "", UNCLEAR),
    ("Benefits\n- Sabbatical (after 5 years)", "", UNCLEAR),
    ("We have spent 10 years in data center operations.", "", NONE_STATED),
    ("Best workplace 5+ years running", "", UNCLEAR),
)

TOTALS: tuple[Sample, ...] = (
    (
        "Requirements\n- Bachelor's degree and 12+ years of planning, or equivalent "
        "years of work experience (16+ years in total)",
        "12r 16r",
        12,
    ),
    (
        "Requirements\n- Master's and 6+ years of planning, or equivalent experience "
        "(10 years total)",
        "6r 10r",
        6,
    ),
    (
        "Requirements\n- 6 years of planning or equivalent, and 2 years of management experience",
        "6r 2r",
        6,
    ),
)

MORE_NEIGHBOURS: tuple[Sample, ...] = (
    ("About you\n- 2+ years as a barista with latte art skills preferred", "2u", UNCLEAR),
    ("Who you might be\n- Someone with 4+ years running community events", "4r", 4),
    ("Essential\n- 2 years' floristry experience\nDesirable\n- 1 year of wedding work", "2r 1u", 2),
    ("Essential criteria\n- 3 years in a busy pharmacy", "3r", 3),
    ("Requirements\n- Own car\nVoted top florist 5 years running.", "", UNCLEAR),
)

LOST_SHAPES: tuple[Sample, ...] = (
    ("Requirements\n- 8+ years of combined experience in roofing and cladding", "8r", 8),
    ("Requirements\n- 8+ years of pastry / chocolate experience", "8r", 8),
    ("Requirements\n- 5+ years of nursing or midwifery recruiting experience", "5r", 5),
    ("Requirements\n- 7+ years in civil, structural or marine engineering", "7r", 7),
    ("Requirements\n- 5-7 years in claims-focused roles", "5-7r", 5),
    ("To thrive in this role, you have\n- 4+ years cooking", "4r", 4),
    ("What you'll need to thrive (requirements)\n- 4+ years cooking", "4r", 4),
    ("You might thrive in this role if\n- 4+ years cooking", "4u", UNCLEAR),
    ("To be a Site Lead at Ambervale you need\n- 4 years on site", "4r", 4),
    ("The qualifications you'll need\n- 4 years on site", "4r", 4),
    ("What's required\n- 4 years on site", "4r", 4),
    ("Proven experience (~6 years minimum)", "6r", 6),
    ("Requirements\n- Proven track record in retail (typically 6-8+ years)", "", UNCLEAR),
    ("Requirements\n- A background in logistics3-5+ years", "", UNCLEAR),
    (
        "Requirements\n- Minimum 5 years of dispatch experience, but typical "
        "candidates have 15+ years",
        "5r",
        UNCLEAR,
    ),
    ("Requirements\n- Experience with sales cycles of 3-9 months", "", UNCLEAR),
    ("Requirements\n- Available for a term of 4-8 months", "", UNCLEAR),
    ("Requirements\n- A degree finished within the last 2 years", "", UNCLEAR),
)

WHOLES_AND_PARTS: tuple[Sample, ...] = (
    (
        "15+ years of progressive experience, including at least 5 years leading teams",
        "15r 5r",
        15,
    ),
    ("6+ years of relevant experience, including at least 4 years leading programs", "6r 4r", 6),
    ("10+ years of experience in ports, with at least 3 years as a supervisor", "10r 3r", 10),
    ("Requirements\n- Ideally 8+ years of experience, with 5+ years in pre-sales", "8p 5r", 5),
    ("Requirements\n- 10 years in operations.", "10r", 10),
    ("Requirements\n- 5+ years of growth or performance marketing", "5r", 5),
    ("Requirements\n- 7-15 years of operations / engineering", "7-15r", 7),
    ("Requirements\n- [0-2] years in sales", "0-2r", 0),
)

SAMPLES: tuple[Sample, ...] = (
    *FORMS,
    *TRADES,
    *PREFERENCE,
    *SEVERAL,
    *NOT_EXPERIENCE,
    *SECOND_STYLE,
    *HEADINGS,
    *TRAPS,
    *COMPANY_YEARS,
    *WISHES_ABOUT_THE_FIELD,
    *HEADING_FAMILIES,
    *YEARS_UNNAMED,
    *TOTALS,
    *MORE_NEIGHBOURS,
    *LOST_SHAPES,
    *WHOLES_AND_PARTS,
)
