from garmin_fit_sdk import Decoder, Stream

stream = Stream.from_file("sampledata/01/01/168285606209_WELLNESS.fit")
decoder = Decoder(stream)
messages, errors = decoder.read()

for key, val in messages.items():
    length = len(val) if hasattr(val, "__len__") else "N/A"
    print(f"{key}: {type(val).__name__}, len={length}")
    if isinstance(val, list) and len(val) > 0:
        print(f"  sample: {val[0]}")
