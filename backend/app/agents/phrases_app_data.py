"""Phrases propres à l'application du passager et questions de sûreté, en français ET en darija.

Le français est EXACTEMENT celui que dit l'appli (mobile/src) ou le serveur (questions de sûreté) : l'appli
retrouve la phrase par son texte (mobile/src/voice/phrases.ts, matchPhrase) et demande son audio darija à
POST /speech. Ajouter une phrase dite par l'appli = l'ajouter ici (sinon elle est dite en français).
Darija : premier jet, À FAIRE RELIRE par une personne qui parle tunisien.
Pure donnée, sans import : lue par phrases.py, phrases_darija.py et mobile/scripts/sync-audio.mjs.
"""

# identifiant : (français, darija)
APP_PHRASES: dict[str, tuple[str, str]] = {
    # --- Accueil, parole ---
    "app_welcome": ("Bonjour, je suis Rafik. Maintenez l'écran n'importe où, et dites-moi où vous voulez aller.",
                    "عسلامة، أنا رفيق. اضغط على الشاشة وين ما تحب وخلّي صبعك، وقلّي وين تحب تمشي."),
    "app_hold_and_speak": ("Maintenez l'écran et parlez.", "اضغط على الشاشة وخلّي صبعك، واحكي."),
    "app_keyboard_open": ("Saisie au clavier ouverte.", "الكلافي تحلّ، تنجم تكتب."),
    "app_write_first": ("Écrivez d'abord votre phrase.", "اكتب جملتك الأوّل."),
    "app_thinking": ("Je réfléchis.", "نخمّم، لحظة."),
    "app_one_moment": ("Un instant.", "لحظة برك."),
    "app_max_duration": ("Durée maximale atteinte.", "وصلت لأقصى وقت."),
    "app_too_short": ("C'était trop court. Maintenez l'écran pendant que vous parlez, puis relâchez.",
                      "كانت قصيرة برشا. خلّي صبعك على الشاشة وانت تحكي، ومبعد نحّيه."),
    "app_silent": ("Je n'ai rien entendu. Rapprochez le téléphone de votre bouche et recommencez.",
                   "ما سمعت شي. قرّب التليفون لفمّك وعاود."),
    "app_record_error": ("L'enregistrement n'a pas marché. Recommencez.", "التسجيل ما خدمش. عاود."),
    "app_request_failed": ("Votre demande n'a pas pu être traitée. Recommencez.", "ما نجّمتش نعدّي طلبك. عاود."),
    "app_no_reply": ("Je n'ai pas eu de réponse. Recommencez dans un instant.", "ما جانيش جواب. عاود بعد شويّة."),
    "app_stt_unavailable": ("La reconnaissance de la voix n'est pas disponible sur le serveur.",
                            "فهم الصوت موش خدّام توّا. تنجم تكتب بالكلافي."),
    "app_no_connection_phrase": ("Pas de connexion au serveur : votre phrase n'est pas partie.",
                                 "ما فمّاش كونيكسيون: كلامك ما وصلش."),
    "app_no_connection_request": ("Pas de connexion au serveur : votre demande n'est pas partie.",
                                  "ما فمّاش كونيكسيون: طلبك ما وصلش."),
    "app_no_connection_answer": (
        "Pas de connexion au serveur : votre réponse n'est pas partie. Réessayez dans un instant.",
        "ما فمّاش كونيكسيون: جوابك ما وصلش. عاود بعد شويّة."),
    "app_not_understood_record": ("Je n'ai pas pu comprendre cet enregistrement. Recommencez.",
                                  "ما فهمتش التسجيل هذا. عاود."),
    "app_not_understood_retry": ("Je n'ai pas compris. Recommencez.", "ما فهمتكش. عاود."),
    "app_not_understood": ("Je n'ai pas compris.", "ما فهمتكش."),
    "app_heard": ("J'ai compris : « {texte} ».", "فهمت: «{texte}»."),
    "app_touch_to_order": ("Pour commander sans la voix, touchez deux fois l'écran.",
                           "باش تطلب من غير صوت، انقر مرّتين على الشاشة."),
    # --- Proposition de course ---
    "app_proposal_question": ("Dites « oui » pour commander, ou « non ».", "قول «إيه» باش نطلب، ولا «لا»."),
    "app_assistance": ("Assistance activée.", "المرافقة مفعّلة."),
    "app_confirm_question": ("Confirmez-vous ?", "نأكّد؟"),
    "app_ordering": ("C'est noté, je commande.", "باهي، نطلبلك توّا."),
    "app_not_ordered": ("D'accord, rien n'est commandé. Dites votre nouvelle destination.",
                        "باهي، ما طلبت شي. قلّي وين تحب تمشي."),
    "app_proposal_expired": (
        "La proposition a expiré. Rien n'a été commandé. Maintenez l'écran et redites votre destination.",
        "الاقتراح وفى وقتو. ما تطلب شي. اضغط على الشاشة وعاود قلّي وين تحب تمشي."),
    "app_position_unknown": (
        "Je ne connais pas votre position. J'utilise le point de départ de la démonstration.",
        "ما نعرفش بلاصتك. باش نستعمل بلاصة البداية متاع العرض."),
    # --- Réglages à la voix ---
    "app_slower": ("D'accord, je parle plus lentement.", "باهي، باش نحكي بالشويّة."),
    "app_faster": ("D'accord, je parle plus vite.", "باهي، باش نحكي أسرع."),
    "app_normal_speed": ("D'accord, vitesse normale.", "باهي، نرجع نحكي عادي."),
    "app_discreet_on": (
        "Mode discret activé. Les messages sensibles attendront : une vibration vous préviendra. "
        "Touchez l'écran pour les écouter.",
        "الوضع الخفي تفعّل. الميساجات الحسّاسة باش تستنّى: التليفون يرعش باش يعلمك. انقر على الشاشة باش تسمعهم."),
    "app_discreet_off": ("Mode discret désactivé.", "الوضع الخفي تنحّى."),
    "app_nothing_held": ("Aucun message en attente.", "ما فمّا حتى ميساج يستنّى."),
    # --- Micro ---
    "app_mic_denied": (
        "Le micro est refusé pour Rafik. Autorisez le micro dans les réglages du téléphone : "
        "Rafik se commande à la voix.",
        "الميكرو ممنوع على رفيق. حلّو من الريڤلاج متاع التليفون: رفيق يخدم بالصوت."),
    "app_mic_explain": (
        "Pour vous entendre, Rafik a besoin du micro. Une fenêtre va s'ouvrir : choisissez « Autoriser ».",
        "باش يسمعك، رفيق يستحق الميكرو. باش تتحل فنيترة: اختار «Autoriser»."),
    "app_mic_thanks": ("Merci. Maintenez l'écran et parlez.", "يعيشك. اضغط على الشاشة وخلّي صبعك، واحكي."),
    "app_mic_needed": (
        "Sans le micro, Rafik ne peut pas vous entendre. Autorisez-le dans les réglages du téléphone.",
        "من غير ميكرو، رفيق ما ينجمش يسمعك. حلّو من الريڤلاج متاع التليفون."),
    # --- Connexion ---
    "app_conn_idle": ("Déconnecté de la course.", "مقصوص على الكورسة."),
    "app_conn_connecting": ("Connexion au serveur en cours.", "قاعد نتكونيكتا للسيرفور."),
    "app_conn_connected": ("Connecté au serveur.", "متكونيكتي، رفيق حاضر."),
    "app_conn_reconnecting": ("Connexion perdue. Reconnexion en cours.", "الكونيكسيون تقصّت. قاعد نعاود نتكونيكتا."),
    "app_conn_failed": ("Le serveur refuse cette version de l'application.", "السيرفور ما قبلش النسخة هذي متاع التطبيقة."),
    # --- États de la course ---
    "app_state_requested": ("Course demandée.", "الكورسة تطلبت."),
    "app_state_driver_assigned": ("Chauffeur attribué.", "لقينالك شيفور."),
    "app_state_driver_en_route": ("Chauffeur en route.", "الشيفور جاي في الطريق."),
    "app_state_driver_arrived": ("Chauffeur arrivé au point de départ.", "الشيفور وصل لبلاصة الركوب."),
    "app_state_picked_up": ("Passager à bord.", "انت راكب في الكرهبة."),
    "app_state_in_progress": ("Trajet en cours.", "الثنية بدات."),
    "app_state_arrived": ("Arrivé à destination.", "وصلنا."),
    "app_state_cancelled": ("Course annulée.", "الكورسة تبطلت."),
    "app_state_replacement_pending": ("Remplacement du véhicule en cours.", "قاعدين نبدّلو الكرهبة."),
    # --- Dernier mètre (écran de l'appli) ---
    "app_lm_searching": ("Je cherche la position de la voiture.", "قاعد نلوّج على بلاصة الكرهبة."),
    "app_lm_car_distance": ("Votre voiture est à environ {distance}.", "الكرهبة متاعك على قريب {distance}."),
    "app_lm_driver_here": ("{chauffeur} est là.", "{chauffeur} وصل."),
    "app_lm_driver_coming": ("{chauffeur} arrive.", "{chauffeur} جاي."),
    "app_lm_car_plate": ("{voiture}, plaque {plaque}.", "{voiture}، النومرو {plaque}."),
    "app_lm_landmark": ("Repère : {repere}.", "العلامة: {repere}."),
    "app_lm_your_code": ("Votre code est {code}. Le chauffeur doit vous le dire avant que vous montiez.",
                         "الكلمة متاعك هي «{code}». الشيفور لازم يقولهالك قبل ما تركب."),
    "app_lm_if_lost": ("Si vous ne trouvez pas la voiture, maintenez l'écran et dites-le.",
                       "كان ما لقيتش الكرهبة، اضغط على الشاشة وقولها."),
    "app_lm_remaining": ("Encore {distance}.", "مازال {distance}."),
    "app_lm_ask_code": ("Demandez le code : {code}.", "اطلب الكلمة: «{code}»."),
    "app_lm_driver_arrived_code": (
        "Votre chauffeur est là. Avant de monter, demandez le code. Le bon code est {code}.",
        "الشيفور متاعك وصل. قبل ما تركب، اسألو على الكلمة. الكلمة الصحيحة هي «{code}»."),
    "app_lm_on_board": ("Vous êtes à bord. Bon trajet.", "انت راكب. طريق السلامة."),
    "app_lm_call_unavailable": (
        "L'appel du chauffeur n'est pas disponible dans cette démo. Dites « je ne trouve pas la voiture » : "
        "il viendra vers vous.",
        "التليفون للشيفور موش متوفّر في العرض هذا. قول «ما لقيتش الكرهبة»: هو يجيك."),
    "app_lm_calling": ("J'appelle votre chauffeur.", "قاعد نطلب الشيفور متاعك."),
    "app_lm_call_failed": ("Je n'arrive pas à ouvrir l'appel sur ce téléphone.", "ما نجّمتش نطلب من التليفون هذا."),
    # --- Écran de trajet (mobile/src/app/passager/trajet.tsx, src/voice/trip.ts) ---
    "app_trip_on_way": ("Vous êtes en route vers {lieu}.", "انت في الطريق لـ {lieu}."),
    "app_trip_on_way_no_place": ("Vous êtes en route.", "انت في الطريق."),
    "app_trip_towards": ("Vers {lieu}.", "ماشين لـ {lieu}."),
    "app_trip_no_position": ("Je n'ai pas encore la position de la voiture.", "مازلت ما عنديش بلاصة الكرهبة."),
    "app_trip_eta": ("Arrivée dans environ {minutes}.", "توصل بعد قريب {minutes}."),
    "app_trip_km": ("Encore environ {km} kilomètres.", "مازال قريب {km} كيلومتر."),
    "app_trip_touch_repeat": ("Touchez l'écran pour réentendre.", "انقر على الشاشة باش تعاود تسمع."),
    "app_trip_answer_help": (
        "Touchez une fois l'écran pour oui, deux fois pour non, ou répondez à voix haute.",
        "انقر مرّة على الشاشة باش تقول «إيه»، مرّتين باش تقول «لا»، ولا جاوب بالصوت."),
    "app_trip_no_answer": ("Sans réponse dans {secondes} secondes, je préviens de l'aide.",
                           "كان ما جاوبتش في {secondes} ثانية، نعلم شكون يعاونك."),
    "app_trip_no_connection": ("Pas de connexion : votre réponse n'est pas partie. Répondez encore.",
                               "ما فمّاش كونيكسيون: جوابك ما وصلش. جاوب مرّة أخرى."),
    "app_trip_sent_yes": ("Réponse envoyée : oui.", "الجواب وصل: إيه."),
    "app_trip_sent_no": ("Réponse envoyée : non.", "الجواب وصل: لا."),
    # --- Questions de sûreté (texte exact du serveur : safety/supervisor.py, agents/guardian*.py) ---
    "safety_route_deviation": ("La voiture s'écarte de l'itinéraire prévu. Tout va bien ?",
                               "الكرهبة خرجت من الثنية المبرمجة. لاباس؟"),
    "safety_unexpected_stop": ("La voiture est arrêtée depuis un moment. Tout va bien ?",
                               "الكرهبة واقفة عندها مدّة. لاباس؟"),
    "safety_impact": ("Un choc a été détecté. Tout va bien ?", "حسّينا بضربة. لاباس؟"),
    "safety_breakdown": ("Le chauffeur signale une panne. Tout va bien ?", "الشيفور قال الكرهبة فيها عطب. لاباس؟"),
    "safety_other": ("Nous avons détecté quelque chose d'inhabituel. Tout va bien ?",
                     "لاحظنا حاجة موش عادية. لاباس؟"),
    "safety_advice_deviation": (
        "La voiture a quitté l'itinéraire prévu. Le chauffeur vous a-t-il prévenu d'un détour ?",
        "الكرهبة خرجت من الثنية المبرمجة. الشيفور قلّك بلّي باش يدور من ثنية أخرى؟"),
    "safety_advice_prolonged_stop": (
        "La voiture est arrêtée depuis plusieurs minutes. Le chauffeur vous a-t-il dit pourquoi ?",
        "الكرهبة واقفة عندها برشا دقايق. الشيفور قلّك علاش؟"),
    "safety_advice_breakdown": ("Le chauffeur signale une panne. Vous a-t-il expliqué la suite ?",
                                "الشيفور قال الكرهبة فيها عطب. فسّرلك شنوّة باش يصير؟"),
    "safety_advice_breakdown_moving": (
        "Le chauffeur signale une panne, mais la voiture roule encore. Vous a-t-il expliqué ce qui se passe ?",
        "الشيفور قال الكرهبة فيها عطب، أما مازالت تمشي. فسّرلك شنوّة صاير؟"),
    "safety_advice_driver_signal": ("Le chauffeur a signalé un imprévu. Vous a-t-il expliqué ce qui se passe ?",
                                    "الشيفور قال صارت حاجة موش متوقّعة. فسّرلك شنوّة صاير؟"),
    "safety_vehicle_stopped": ("La voiture est-elle à l'arrêt ?", "الكرهبة واقفة؟"),
    "safety_driver_explained": ("Le chauffeur vous a-t-il expliqué ce qui se passe ?", "الشيفور فسّرلك شنوّة صاير؟"),
    "safety_felt_shock": ("Avez-vous ressenti un choc ?", "حسّيت بضربة؟"),
    # --- Comment répondre (libellés traduits par phrases_darija, voir CHOICE_TEXT_DARIJA) ---
    "app_answer_2": ("Répondez : « {choix_1} » ou « {choix_2} ».", "جاوب: «{choix_1}» ولا «{choix_2}»."),
    "app_answer_3": ("Répondez : « {choix_1} », « {choix_2} » ou « {choix_3} ».",
                     "جاوب: «{choix_1}»، «{choix_2}» ولا «{choix_3}»."),
    "app_answer_4": ("Répondez : « {choix_1} », « {choix_2} », « {choix_3} » ou « {choix_4} ».",
                     "جاوب: «{choix_1}»، «{choix_2}»، «{choix_3}» ولا «{choix_4}»."),
}

# Libellés de choix (texte exact envoyé dans `choices`) → darija, pour app_answer_*. Un lieu reste tel quel.
CHOICE_TEXT_DARIJA: dict[str, str] = {
    "Oui, tout va bien": "إيه، لاباس",
    "Non, j'ai besoin d'aide": "لا، نستحق معاونة",
    "J'ai besoin d'aide": "نستحق معاونة",
    "Oui, elle est arrêtée": "إيه، واقفة",
    "Non, elle roule": "لا، تمشي",
    "Oui, il m'a expliqué": "إيه، فسّرلي",
    "Non, il n'a rien dit": "لا، ما قال شي",
    "Non": "لا",
    "Oui": "إيه",
    "Oui, un choc": "إيه، ضربة",
    "Aucun de ces lieux": "حتى بلاصة منهم",
    "Oui, annuler": "إيه، بطّل",
    "Non, garder la course": "لا، خلّي الكورسة",
    "J'ai trouvé la voiture": "لقيت الكرهبة",
    "Je ne trouve pas la voiture": "ما لقيتش الكرهبة",
}
