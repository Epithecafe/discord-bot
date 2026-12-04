Je veux faire un bot discord. Ce bot est censé gérer le membrage des gens de mon association sur son serveur discord.

La liste des membres sera stockée sur une base de donnée sqlite.

Il y a plusieurs commandes :

- /member <login> <full name> : Ajouter à la base de donnée l'id du profil discord, le nom complet ("John Doe"), et la date de membrage. Accessible seulement aux gens qui ont le rôle "bureau"
- /info <login> : Envoie en MP les infos de membrage, avec la dernière date de membrage. Accessible seulement aux gens qui ont le rôle "Membre"
- /export : Envoie l'ensemble de la base de donnée. Accessible seulement aux gens qui ont le rôle "bureau"
- /demembrer <login> : Met fin à l'adhésion d'une personne sans supprimer ses informations de la base. Elle perd le rôle "Membre" et reçoit "visiting". Accessible seulement aux gens qui ont le rôle "bureau"
- /non_membres : Liste les personnes présentes sur le serveur (hors bots) qui ne sont pas dans la base de donnée. Accessible seulement aux gens qui ont le rôle "bureau"

Une adhésion est valable un an (réglable avec MEMBERSHIP_DURATION_DAYS) à partir de la dernière date de membrage.

Rôles : toute personne présente sur le serveur sans adhésion en cours (jamais membre ou adhésion expirée) a le rôle "visiting". Les personnes avec une adhésion en cours ont le rôle "Membre" et pas "visiting".
- Quand une adhésion expire, la personne perd "Membre" et récupère "visiting" (vérification au démarrage puis toutes les heures).
- Quand une personne rejoint le serveur, elle reçoit "Membre" si son adhésion est en cours, sinon "visiting".
- /member donne "Membre" et retire "visiting".
- Les informations des personnes ne sont jamais supprimées de la base, même après expiration.
