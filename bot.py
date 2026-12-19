
import random

BOT_NAME = "Ibosh Bots"

jokes = [
    "Telefon niyə yatmır? Çünki daim enerjiyə ehtiyacı var! 😂",
    "Proqramçı niyə çay içir? Çünki Java sevir! ☕",
    "Musiqiçi niyə xoşbəxtdir? Çünki həyatı ritmlidir! 🎵"
]

songs = [
    "The Weeknd - Blinding Lights",
    "Imagine Dragons - Believer",
    "Alan Walker - Faded"
]

def menu():
    print(f"""
🔥 {BOT_NAME}

1. Zarafat
2. Musiqi tövsiyəsi
3. Viktorina
4. Haqqında
5. Çıxış
""")

def quiz():
    answer = input("Hansı alət 6 simə malikdir? ")
    if answer.lower() in ["gitara", "gitar"]:
        print("Düz tapdın! 🎉")
    else:
        print("Bir də cəhd et! 😊")

print(f"🤖 {BOT_NAME} işə düşdü!")

while True:
    menu()
    choice = input("Əmr seç: ")

    if choice == "1":
        print(random.choice(jokes))
    elif choice == "2":
        print("🎵", random.choice(songs))
    elif choice == "3":
        quiz()
    elif choice == "4":
        print("Ibosh Bots - Music & Entertainment")
    elif choice == "5":
        print("Görüşənədək!")
        break
    else:
        print("Yanlış seçim!")
