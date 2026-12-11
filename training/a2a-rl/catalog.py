"""A2A Agent Cards for the two TaskBench domains (SPEC 1.1).

Every TaskBench tool is one skill of one A2A agent. Names, descriptions and input fields are written
here once, in English, so the cards are deterministic and do not need the downloaded dataset.
dailylifeapis fields are the tool `parameters` of TaskBench's tool_desc.json; huggingface fields
follow SPEC 1.1 (one input -> the type name; two inputs -> the named pairs).

    cards(domain)       -> list of Agent Card dicts (A2A v1.0 field names, trimmed)
    skill_index(domain) -> {skill: {"agent", "fields": {name: {"type", "desc"}}, "output_kind"}}
    DOMAINS             -> ("dailylifeapis", "huggingface")
"""
from __future__ import annotations

import copy
import re

DOMAINS = ("dailylifeapis", "huggingface")
DEPENDENCY = {"dailylifeapis": "temporal", "huggingface": "resource"}
ID_PREFIX = {"dailylifeapis": "dl", "huggingface": "hf"}
AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

# ---------------------------------------------------------------------------------------------
# Agents: (agent id, name, description, [skill ids]) in SPEC 1.1 order.
# ---------------------------------------------------------------------------------------------
_AGENTS = {
    "dailylifeapis": [
        ("weather", "Weather Agent", "Looks up the weather forecast for a place and a date.",
         ["get_weather"]),
        ("search", "Search Agent", "Searches the web with a search engine and fetches the latest news on a topic.",
         ["search_by_engine", "get_news_for_topic"]),
        ("finance", "Finance Agent",
         "Handles the person's money: stock trades, online banking, credit cards, bills, tax returns and insurance.",
         ["stock_operation", "online_banking", "pay_for_credit_card", "daily_bill_payment", "do_tax_return",
          "buy_insurance"]),
        ("travel", "Travel Agent", "Books flights, hotels and rental cars and applies for passports.",
         ["book_flight", "book_hotel", "book_car", "apply_for_passport"]),
        ("dining", "Dining Agent", "Reserves restaurant tables and orders food for delivery.",
         ["book_restaurant", "order_food_delivery"]),
        ("shopping", "Shopping Agent", "Buys products online, sells items in online stores and sends packages.",
         ["online_shopping", "sell_item_online", "deliver_package"]),
        ("messaging", "Messaging Agent", "Sends messages and places calls for the person.",
         ["send_email", "send_sms", "share_by_social_network", "make_video_call", "make_voice_call"]),
        ("meetings", "Meetings Agent", "Organizes online meetings and joins them for the person.",
         ["organize_meeting_online", "attend_meeting_online"]),
        ("learning", "Learning and Career Agent",
         "Applies for jobs, enrolls the person in university courses and borrows books from online libraries.",
         ["apply_for_job", "enroll_in_course", "borrow_book_online"]),
        ("consult", "Consultation Agent", "Arranges online consultations with doctors and lawyers.",
         ["see_doctor_online", "consult_lawyer_online"]),
        ("mobility", "Mobility Agent", "Orders taxis and lets the person's self-driving car drive to a destination.",
         ["order_taxi", "auto_driving_to_destination"]),
        ("media", "Media Agent", "Plays music and movies by their title.",
         ["play_music_by_title", "play_movie_by_title"]),
        ("productivity", "Productivity Agent",
         "Takes notes, records audio, prints documents, manages software and sets alarms.",
         ["take_note", "recording_audio", "print_document", "software_management", "set_alarm"]),
        ("robot", "Home Robot Agent", "Has the home robot do housework by following an instruction.",
         ["auto_housework_by_robot"]),
    ],
    "huggingface": [
        ("text_understanding", "Text Understanding Agent",
         "Analyzes text: labels entities in it, answers questions from a passage and compares two texts.",
         ["token-classification", "question-answering", "sentence-similarity"]),
        ("text_generation", "Text Generation Agent",
         "Writes text: translates, summarizes, replies in conversation and generates new text from a prompt.",
         ["translation", "summarization", "conversational", "text-generation"]),
        ("vision", "Vision Agent",
         "Analyzes images: classifies them, detects objects, segments them, estimates depth, describes them and "
         "classifies table images.",
         ["image-classification", "object-detection", "image-segmentation", "depth-estimation", "image-to-text",
          "tabular-classification"]),
        ("media_generation", "Media Generation Agent",
         "Creates and edits media: generates images and videos from text and transforms or edits images.",
         ["text-to-image", "image-to-image", "image-editing", "text-to-video"]),
        ("visual_qa", "Visual Question Answering Agent",
         "Answers questions about photos and about document images.",
         ["visual-question-answering", "document-question-answering"]),
        ("speech", "Speech and Audio Agent",
         "Turns text into speech and speech into text, and processes or classifies audio clips.",
         ["text-to-speech", "automatic-speech-recognition", "audio-to-audio", "audio-classification"]),
    ],
}

# ---------------------------------------------------------------------------------------------
# Skills: id -> (name, one-sentence description, [(field, type, field description)], output kind)
# ---------------------------------------------------------------------------------------------
_DL = {
    "get_weather": ("Get Weather", "Get the weather for a specific city on a specific day.",
                    [("location", "string", "the location to get the weather for"),
                     ("date", "date", "the date to get the weather for")]),
    "get_news_for_topic": ("Get News for Topic", "Get the latest news on a specific topic.",
                           [("topic", "string", "the topic to get the news for")]),
    "stock_operation": ("Stock Operation", "Do a specific operation on a specific stock.",
                        [("stock", "string", "the stock to do the operation on"),
                         ("operation", "string", "the operation to do, eg. buy, sell, short, cover etc.")]),
    "book_flight": ("Book Flight", "Book a flight on a specific date from one location to another.",
                    [("date", "date", "the date to book the flight for"),
                     ("from", "string", "the location to book the flight from"),
                     ("to", "string", "the location to book the flight to")]),
    "book_hotel": ("Book Hotel", "Book a specific hotel for a specific date.",
                   [("date", "date", "the date to book the hotel for"),
                    ("name", "string", "the name of the hotel to book")]),
    "book_restaurant": ("Book Restaurant", "Book a specific restaurant for a specific date.",
                        [("date", "date", "the date to book the restaurant for"),
                         ("name", "string", "the name of the restaurant to book")]),
    "book_car": ("Book Car", "Book a rental car for a specific date in a specific location.",
                 [("date", "date", "the date to book the car for"),
                  ("location", "string", "the location to book the car in")]),
    "online_shopping": ("Online Shopping", "Buy a product from a specific website.",
                        [("website", "string", "the website to buy the product from, eg. Amazon, Ebay, Taobao etc."),
                         ("product", "string", "the product to buy")]),
    "send_email": ("Send Email", "Send an email to a specific email address.",
                   [("email_address", "string", "the email address to send the email to"),
                    ("content", "string", "the content of the email")]),
    "send_sms": ("Send SMS", "Send an SMS to a specific phone number.",
                 [("phone_number", "string", "the phone number to send the sms to"),
                  ("content", "string", "the content of the sms")]),
    "share_by_social_network": ("Share by Social Network", "Share specific content on a specific social network.",
                                [("content", "string", "the content to share"),
                                 ("social_network", "string",
                                  "the social network to share the content by, eg. Wechat, Facebook, Twitter, "
                                  "Weibo etc.")]),
    "search_by_engine": ("Search by Engine", "Search for a specific query with a specific search engine.",
                         [("query", "string", "the content to search"),
                          ("engine", "string", "the search engine to use, eg. Google, Bing, Baidu etc.")]),
    "apply_for_job": ("Apply for Job", "Apply for a specific job.",
                      [("job", "string", "the job to apply for")]),
    "see_doctor_online": ("See Doctor Online", "See a specific doctor online about a specific disease.",
                          [("disease", "string", "the disease to see the doctor for"),
                           ("doctor", "string", "the doctor to see")]),
    "consult_lawyer_online": ("Consult Lawyer Online", "Consult a specific lawyer online about a specific legal issue.",
                              [("issue", "string", "the legal issue to consult the lawyer for"),
                               ("lawyer", "string", "the lawyer to consult")]),
    "enroll_in_course": ("Enroll in Course", "Enroll in a specific course at a specific university.",
                         [("course", "string", "the course to enroll in"),
                          ("university", "string", "the university to enroll in the course at")]),
    "buy_insurance": ("Buy Insurance", "Buy a specific insurance from a specific insurance company.",
                      [("insurance", "string", "the insurance to buy"),
                       ("company", "string", "the insurance company to buy the insurance from")]),
    "online_banking": ("Online Banking", "Do a specific banking operation online at a specific bank.",
                       [("instruction", "string", "the banking instruction to do, eg. transfer, deposit, withdraw etc."),
                        ("bank", "string", "the bank to do the banking operation at")]),
    "daily_bill_payment": ("Daily Bill Payment", "Pay a specific household bill.",
                           [("bill", "string", "the bill to pay, eg. electricity, water, gas, phone, internet etc.")]),
    "sell_item_online": ("Sell Item Online", "Sell a specific item at a specific online store.",
                         [("item", "string", "the item to sell"),
                          ("store", "string", "the online store to sell the item at, eg. Amazon, Ebay, Taobao etc.")]),
    "do_tax_return": ("Do Tax Return", "Do the tax return for a specific year.",
                      [("year", "string", "the year to do the tax return for")]),
    "apply_for_passport": ("Apply for Passport", "Apply for a passport of a specific country.",
                           [("country", "string", "the country to apply for the passport for")]),
    "pay_for_credit_card": ("Pay for Credit Card", "Pay the bill of a specific credit card.",
                            [("credit_card", "string", "the credit card to pay for")]),
    "auto_housework_by_robot": ("Housework by Robot", "Let the home robot do housework by following an instruction.",
                                [("instruction", "string",
                                  "the instruction to let the robot follow, eg. clean the floor, wash the dishes, "
                                  "do the laundry etc.")]),
    "auto_driving_to_destination": ("Auto Driving to Destination", "Let the self-driving car drive to a specific destination.",
                                    [("destination", "string", "the destination to drive to")]),
    "deliver_package": ("Deliver Package", "Deliver a specific package to a specific destination.",
                        [("package", "string", "the package to deliver"),
                         ("destination", "string", "the destination to deliver the package to")]),
    "order_food_delivery": ("Order Food Delivery",
                            "Order a specific food on a specific platform for delivery to a specific location.",
                            [("food", "string", "the food to order"),
                             ("location", "string", "the location to deliver the food to"),
                             ("platform", "string", "the platform to order the food at, eg. Uber Eats, Meituan Waimai etc.")]),
    "order_taxi": ("Order Taxi", "Order a taxi to a specific location on a specific platform.",
                   [("location", "string", "the location to order the taxi to"),
                    ("platform", "string", "the platform to order the taxi at, eg. Uber, Didi etc.")]),
    "play_music_by_title": ("Play Music by Title", "Play a specific piece of music by its title.",
                            [("title", "string", "the title of the music to play")]),
    "play_movie_by_title": ("Play Movie by Title", "Play a specific movie by its title.",
                            [("title", "string", "the title of the movie to play")]),
    "take_note": ("Take Note", "Take a note.",
                  [("content", "string", "the content of the note")]),
    "borrow_book_online": ("Borrow Book Online", "Borrow a specific book from a specific library online.",
                           [("book", "string", "the book to borrow"),
                            ("library", "string", "the library to borrow the book from")]),
    "recording_audio": ("Record Audio", "Record an audio clip.",
                        [("content", "string", "the content of the audio")]),
    "make_video_call": ("Make Video Call", "Make a video call to a specific phone number.",
                        [("phone_number", "string", "the phone number to make the video call to")]),
    "make_voice_call": ("Make Voice Call", "Make a voice call to a specific phone number.",
                        [("phone_number", "string", "the phone number to make the voice call to")]),
    "organize_meeting_online": ("Organize Meeting Online", "Organize an online meeting about a specific topic.",
                                [("topic", "string", "the topic of the meeting")]),
    "attend_meeting_online": ("Attend Meeting Online", "Attend an online meeting about a specific topic.",
                              [("topic", "string", "the topic of the meeting")]),
    "software_management": ("Software Management", "Manage a specific software by a specific instruction.",
                            [("software", "string", "the software to manage"),
                             ("instruction", "string", "the instruction to manage the software by, eg. install, "
                                                       "uninstall, update etc.")]),
    "print_document": ("Print Document", "Print a specific document.",
                       [("document", "string", "the document to print")]),
    "set_alarm": ("Set Alarm", "Set an alarm for a specific time.",
                  [("time", "string", "the time to set the alarm for")]),
}

# huggingface: TaskBench task name -> (description, fields, output kind). Skill id = kebab-case of the name.
_HF = {
    "Token Classification": (
        "Labels tokens in a text, such as named entities (people, places, dates) or parts of speech, and returns the labels as text.",
        [("text", "text", "the text to label")], "text"),
    "Question Answering": (
        "Answers a question from a given passage of text and returns the answer as text.",
        [("context", "text", "the text that contains the answer"),
         ("question", "text", "the question to answer")], "text"),
    "Sentence Similarity": (
        "Scores how similar in meaning two texts are and returns the score as text.",
        [("text_1", "text", "the first text"), ("text_2", "text", "the second text")], "text"),
    "Translation": (
        "Translates a text from one language into another and returns the translated text.",
        [("text", "text", "the text to translate")], "text"),
    "Summarization": (
        "Writes a shorter version of a text that keeps its important information.",
        [("text", "text", "the text to summarize")], "text"),
    "Conversational": (
        "Generates a relevant, coherent conversational reply to a prompt, as a chatbot or voice assistant would.",
        [("text", "text", "the prompt or message to reply to")], "text"),
    "Text Generation": (
        "Generates new text from a prompt, for example by continuing, completing or paraphrasing it.",
        [("text", "text", "the prompt or text to start from")], "text"),
    "Image Classification": (
        "Assigns one class label to a whole image and returns the label as text.",
        [("image", "image", "the image to classify")], "text"),
    "Object Detection": (
        "Detects and labels the objects in an image and returns the detected objects as text.",
        [("image", "image", "the image to detect objects in")], "text"),
    "Image Segmentation": (
        "Divides an image into labeled regions and returns the segmentation as an image.",
        [("image", "image", "the image to segment")], "image"),
    "Depth Estimation": (
        "Estimates how far the objects in an image are from the camera and returns a depth map image.",
        [("image", "image", "the image to estimate depth for")], "image"),
    "Image-to-Text": (
        "Describes an image or reads the text in it (captioning or OCR) and returns text.",
        [("image", "image", "the image to describe or read")], "text"),
    "Tabular Classification": (
        "Classifies a table that is given as an image and returns the class as text.",
        [("image", "image", "the image of the table to classify")], "text"),
    "Text-to-Image": (
        "Generates an image from a text description.",
        [("text", "text", "the description of the image to generate")], "image"),
    "Image-to-Image": (
        "Transforms or enhances an image to match a target style or domain and returns the new image.",
        [("image", "image", "the source image to transform")], "image"),
    "Image Editing": (
        "Edits an image by following a text instruction and returns the edited image.",
        [("instruction", "text", "what to change in the image"),
         ("image", "image", "the image to edit")], "image"),
    "Text-to-Video": (
        "Generates a video from a text description.",
        [("text", "text", "the description of the video to generate")], "video"),
    "Visual Question Answering": (
        "Answers a question about the content of an image and returns the answer as text.",
        [("image", "image", "the image the question is about"),
         ("question", "text", "the question to answer")], "text"),
    "Document Question Answering": (
        "Answers a question about a document image, such as a scanned form or invoice, and returns the answer as text.",
        [("image", "image", "the document image"),
         ("question", "text", "the question to answer")], "text"),
    "Text-to-Speech": (
        "Converts a text into spoken audio.",
        [("text", "text", "the text to speak")], "audio"),
    "Automatic Speech Recognition": (
        "Transcribes the speech in an audio clip into text.",
        [("audio", "audio", "the audio to transcribe")], "text"),
    "Audio-to-Audio": (
        "Transforms an audio clip, for example by removing noise or separating voices, and returns new audio.",
        [("audio", "audio", "the audio to process")], "audio"),
    "Audio Classification": (
        "Classifies an audio clip, for example by speaker, emotion or kind of sound, and returns the label as text.",
        [("audio", "audio", "the audio to classify")], "text"),
}


def kebab(task_name: str) -> str:
    """TaskBench huggingface task name -> skill id (`Image-to-Image` -> `image-to-image`)."""
    return re.sub(r"[\s_]+", "-", task_name.strip().lower())


# skill id -> TaskBench task name (huggingface), and the reverse
HF_TASK_BY_SKILL = {kebab(name): name for name in _HF}
HF_SKILL_BY_TASK = {name: kebab(name) for name in _HF}


def _skill_table(domain: str) -> dict:
    """skill id -> {name, sentence, fields: [(name, type, desc)], output_kind}"""
    if domain == "dailylifeapis":
        return {sid: {"name": name, "sentence": sent, "fields": fields, "output_kind": "status"}
                for sid, (name, sent, fields) in _DL.items()}
    if domain == "huggingface":
        return {kebab(task): {"name": task, "sentence": sent, "fields": fields, "output_kind": out}
                for task, (sent, fields, out) in _HF.items()}
    raise ValueError(f"unknown domain {domain!r}")


def _skill_description(sk: dict) -> str:
    inputs = "; ".join(f"{n} ({t}) — {d}" for n, t, d in sk["fields"])
    return f"{sk['sentence']} Input (DataPart): {inputs}."


def _build_cards(domain: str) -> list[dict]:
    table = _skill_table(domain)
    tag0 = "external" if domain == "dailylifeapis" else "model"
    cards = []
    for agent_id, name, desc, skills in _AGENTS[domain]:
        card_skills = []
        for sid in skills:
            sk = table[sid]
            tags = [tag0] + [f"input:{n}" for n, _, _ in sk["fields"]]
            if domain == "huggingface":
                tags.append(f"output:{sk['output_kind']}")
            card_skills.append({"id": sid, "name": sk["name"], "description": _skill_description(sk),
                                "tags": tags, "inputModes": ["application/json"],
                                "outputModes": ["application/json"]})
        cards.append({"id": agent_id, "name": name, "description": desc, "skills": card_skills})
    return cards


def _build_index(domain: str) -> dict:
    table = _skill_table(domain)
    idx = {}
    for agent_id, _, _, skills in _AGENTS[domain]:
        for sid in skills:
            sk = table[sid]
            idx[sid] = {"agent": agent_id,
                        "fields": {n: {"type": t, "desc": d} for n, t, d in sk["fields"]},
                        "output_kind": sk["output_kind"]}
    return idx


def _self_check() -> None:
    for domain in DOMAINS:
        table = _skill_table(domain)
        listed = [s for _, _, _, skills in _AGENTS[domain] for s in skills]
        assert len(listed) == len(set(listed)), f"{domain}: a skill is listed under two agents"
        assert set(listed) == set(table), f"{domain}: agents and skills disagree"
        for agent_id, *_ in _AGENTS[domain]:
            assert AGENT_ID_RE.match(agent_id), agent_id
        for sid, sk in table.items():
            assert len(sk["sentence"].split()) <= 25, f"{sid}: description longer than 25 words"
    assert len(_AGENTS["dailylifeapis"]) == 14 and len(_DL) == 40
    assert len(_AGENTS["huggingface"]) == 6 and len(_HF) == 23


_self_check()
_CARDS = {d: _build_cards(d) for d in DOMAINS}
_INDEX = {d: _build_index(d) for d in DOMAINS}


def cards(domain: str) -> list[dict]:
    """All Agent Cards of a domain (a fresh copy each call)."""
    if domain not in _CARDS:
        raise ValueError(f"unknown domain {domain!r}")
    return copy.deepcopy(_CARDS[domain])


def skill_index(domain: str) -> dict:
    """{skill: {"agent", "fields": {name: {"type", "desc"}}, "output_kind"}} (a fresh copy each call)."""
    if domain not in _INDEX:
        raise ValueError(f"unknown domain {domain!r}")
    return copy.deepcopy(_INDEX[domain])


def agent_ids(domain: str) -> list[str]:
    return [a for a, *_ in _AGENTS[domain]]


if __name__ == "__main__":
    import json
    import sys

    dom = sys.argv[1] if len(sys.argv) > 1 else "dailylifeapis"
    print(json.dumps({"agents": cards(dom)}, ensure_ascii=False, indent=2))
