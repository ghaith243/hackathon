// FICHIER GÉNÉRÉ par scripts/sync-audio.mjs : ne pas modifier à la main.
// Source du texte : backend/app/agents/phrases.py (B). Enregistrements : assets/audio/ (F).

/** Identifiant de phrase → modèle français, avec ses emplacements {lieu}, {prix}… */
export const CATALOG: Readonly<Record<string, string>> = {
  "ride_proposal": "Course vers {lieu}, {prix}. Un chauffeur arrive dans {minutes}. Confirmez-vous ?",
  "ride_proposal_indicative": "Course vers {lieu}, environ {prix}, tarif indicatif. Un chauffeur arrive dans {minutes}. Confirmez-vous ?",
  "ride_proposal_relative": "Votre proche vous propose une course vers {lieu}, {prix}. Un chauffeur arrive dans {minutes}. Confirmez-vous ?",
  "ride_proposal_relative_indicative": "Votre proche vous propose une course vers {lieu}, environ {prix}, tarif indicatif. Un chauffeur arrive dans {minutes}. Confirmez-vous ?",
  "clarify_2": "J'ai trouvé deux lieux : {option_1}, ou {option_2}. Lequel voulez-vous ?",
  "clarify_3": "J'ai trouvé trois lieux : {option_1}, {option_2}, ou {option_3}. Lequel voulez-vous ?",
  "ride_confirmed": "C'est confirmé. {chauffeur} arrive dans {minutes}. Voiture : {voiture}.",
  "ride_declined": "D'accord, je ne commande pas cette course.",
  "nothing_ordered": "D'accord, je ne commande rien.",
  "proposal_expired": "Cette proposition n'est plus valable. Dites-moi où vous voulez aller.",
  "off_topic": "Je peux vous aider à commander une course. Où voulez-vous aller ?",
  "reformulate": "Je n'ai pas bien compris. Pouvez-vous répéter votre destination ?",
  "no_driver": "Aucun chauffeur formé à l'accompagnement n'est libre pour le moment. Vous pouvez réessayer dans quelques minutes.",
  "no_location": "Je n'arrive pas à vous localiser. Vérifiez que la localisation est activée.",
  "ride_already_active": "Vous avez déjà une course en cours.",
  "cancel_question": "Voulez-vous annuler votre course ?",
  "ride_cancelled": "Votre course est annulée.",
  "cancel_kept": "D'accord, votre course est maintenue.",
  "question_closed": "Cette question n'est plus valable. Dites-moi ce que vous souhaitez.",
  "nothing_to_cancel": "Vous n'avez pas de course en cours.",
  "service_unavailable": "Le service est momentanément indisponible. Réessayez dans un instant.",
  "breakdown_replacing": "{ancien} signale une panne, je vous commande une autre voiture.",
  "replacement_coming": "{nouveau} arrive dans {minutes}. Voiture : {voiture}. Le trajet avec {ancien} ne vous sera pas facturé.",
  "replacement_coming_pickup": "{nouveau} arrive dans {minutes}. Voiture : {voiture}. Le prix de votre course ne change pas.",
  "replacement_unavailable": "Aucun chauffeur formé à l'accompagnement n'est libre pour le moment. Un opérateur s'occupe de vous.",
  "lm_passenger_guidance": "Votre voiture est à {distance}. Elle s'arrête devant {repere}, à {distance_repere} {direction} de vous : {indice}. Le chauffeur dira le mot « {code} ».",
  "lm_passenger_no_landmark": "Votre voiture est à {distance}. Restez où vous êtes : le chauffeur vient vers vous et dira le mot « {code} ».",
  "lm_passenger_new_landmark": "Autre repère : {repere}, à {distance_repere} {direction} de vous : {indice}. La voiture s'arrête là.",
  "lm_passenger_ringing": "Je fais sonner votre téléphone pour que le chauffeur vous entende. Restez où vous êtes.",
  "lm_passenger_wait": "Le chauffeur vous cherche. Restez où vous êtes, il dira le mot « {code} ».",
  "lm_passenger_driver_coming": "Le chauffeur sort de la voiture et vient vers vous à pied. Restez où vous êtes, il dira le mot « {code} ».",
  "lm_found": "Parfait. Le chauffeur vous indique la portière. Bon trajet.",
  "lm_closed": "Le guidage vers la voiture est terminé.",
  "lm_unclear": "Je n'ai pas compris. Dites « je ne trouve pas la voiture » ou « j'ai trouvé la voiture ».",
  "lm_driver_guidance": "Le passager est aveugle ou malvoyant. Il vous attend devant {repere}, à {distance} {direction} de vous. Arrêtez-vous là. Annoncez-vous à voix haute avec votre prénom et le mot « {code} », proposez votre bras sans le tirer, et indiquez la portière arrière droite, côté trottoir.",
  "lm_driver_guidance_no_landmark": "Le passager est aveugle ou malvoyant. Il vous attend au point de prise en charge, à {distance} {direction} de vous. Annoncez-vous à voix haute avec votre prénom et le mot « {code} », proposez votre bras sans le tirer, et indiquez la portière arrière droite, côté trottoir.",
  "lm_driver_new_landmark": "Le passager ne trouve pas la voiture. Rejoignez {repere}, à {distance} {direction} de vous, et annoncez-vous à voix haute avec le mot « {code} ».",
  "lm_driver_ringing": "Le téléphone du passager sonne : écoutez et allez vers la sonnerie. Annoncez-vous à voix haute avec le mot « {code} ».",
  "lm_driver_go_to_passenger": "Le passager ne trouve toujours pas la voiture. Garez-vous, sortez et allez vers lui à pied en disant le mot « {code} ». Proposez votre bras.",
  "choice_none": "Aucun de ces lieux",
  "choice_yes": "Oui, annuler",
  "choice_no": "Non, garder la course",
  "choice_found": "J'ai trouvé la voiture",
  "choice_lost": "Je ne trouve pas la voiture"
};

/** Morceau enregistré (« ride_proposal_1 », « ride_declined ») → fichier audio. */
export const AUDIO: Readonly<Record<string, number>> = {
};
