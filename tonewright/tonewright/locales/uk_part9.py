"""Ukrainian: a longer effect preview from where you listen, and noise reduction for noise that changes, wind and
sudden noises."""
# fmt: off
MESSAGES = {
    # the effect dialog's preview
    "Preview length": "Прослуховування",
    "min": "хв",
    "from {}, in a loop": "з {0}, по колу",
    # noise reduction
    "Removes background noise and leaves the voice or the music alone: steady hiss, hum or room tone; noise that changes, like a hall, traffic or aircraft; wind; and sudden coughs, sneezes, barks or knocks. For steady noise, capturing a stretch of pure noise as the sample works best.":
        "Прибирає фоновий шум і не чіпає голос чи музику: рівномірне шипіння, гудіння або шум приміщення; "
        "шум, що змінюється, як-от у залі, від транспорту чи літаків; вітер; а також раптовий кашель, чхання, "
        "гавкіт чи стукіт. Для рівномірного шуму найкраще записати зразок чистого шуму.",
    "Follow noise that changes (hall, traffic, aircraft)": "Стежити за шумом, що змінюється (зал, транспорт, літаки)",
    "Steady noise is measured once for the whole recording. Noise that rises and falls (a hall filling up, passing traffic, an aircraft or a helicopter) is measured afresh every few seconds.":
        "Рівномірний шум вимірюється один раз для всього запису. Шум, що наростає й стихає (зал заповнюється "
        "людьми, проїжджає транспорт, пролітає літак чи гелікоптер), вимірюється заново кожні кілька секунд.",
    "Wind and sudden noises": "Вітер і раптові звуки",
    "Wind and rumble": "Вітер і гул",
    "Takes down the low roar of wind on the microphones, a tent or a marquee flapping, and handling rumble. Works best on stereo recordings, where wind sounds different in each microphone.":
        "Приглушує низький гул вітру в мікрофонах, лопотіння намету чи шатра та стукіт від дотиків до мікрофона. "
        "Найкраще працює на стереозаписах: там вітер у кожному мікрофоні звучить по-різному.",
    "Sudden noises": "Раптові звуки",
    "Turns down short bursts far louder than the voice or music around them: coughs, sneezes, barks, knocks, a dropped object. A single drum hit far above the music can be caught too, so keep this low on songs.":
        "Приглушує короткі сплески, набагато гучніші за голос чи музику довкола: кашель, чхання, гавкіт, стукіт, "
        "падіння предмета. Окремий удар барабана, що дуже вибивається з музики, теж може потрапити під дію, тому "
        "на піснях тримайте це значення низьким.",
    # its presets
    "Steady hiss and hum": "Рівномірне шипіння й гудіння",
    "Conference hall": "Конференц-зал",
    "Outdoors: wind, tent, marquee": "Надворі: вітер, намет, шатро",
    "Traffic, aircraft, helicopters": "Транспорт, літаки, гелікоптери",
    "Coughs and sneezes in a talk": "Кашель і чхання під час виступу",
    "Live music, gently": "Жива музика, делікатно",

    # Voice Denoise (AI)
    "Voice Denoise (AI)": "Шумоподавлення голосу (ШІ)",
    "A small neural network (RNNoise) trained on voices takes away whatever is not a voice: hiss, traffic, wind, "
    "hum, clicks, a room. Made for speech, podcasts and audiobooks; on music it takes away instruments too, so use "
    "Noise Reduction there.":
        "Невелика нейромережа (RNNoise), навчена на голосах, прибирає все, що не є голосом: шипіння, транспорт, "
        "вітер, гудіння, клацання, відлуння кімнати. Створена для мовлення, подкастів і аудіокниг; на музиці вона "
        "прибирає й інструменти, тож там використовуйте «Шумоподавлення».",
    "Voice (keeps laughter and breaths)": "Голос (сміх і подих лишаються)",
    "Speech only (strongest)": "Лише мовлення (найсильніше)",
    "Any sound (gentlest)": "Будь-який звук (найделікатніше)",
    "Strength": "Сила",
    "Lower it to blend some of the original back in, if the voice starts to sound processed.":
        "Зменште, щоб домішати трохи оригіналу, якщо голос почне звучати обробленим.",
    "Podcast or audiobook": "Подкаст або аудіокнига",
    "Noisy street": "Гамірна вулиця",
    "Gentle clean-up": "Делікатне очищення",

    # Audiobook format
    "Format": "Формат",
    "M4B (AAC, for Apple Books and audiobook players)": "M4B (AAC, для Apple Books і програм для аудіокниг)",
    "MP3 (plays everywhere)": "MP3 (грає будь-де)",
    "M4B is the audiobook format of Apple Books. MP3 plays on any device, with its cover; audiobook players show "
    "its chapters too.":
        "M4B — формат аудіокниг Apple Books. MP3 грає на будь-якому пристрої разом з обкладинкою; програми для "
        "аудіокниг показують і його розділи.",
    "MP3 audiobook (*.mp3)": "Аудіокнига MP3 (*.mp3)",
}
