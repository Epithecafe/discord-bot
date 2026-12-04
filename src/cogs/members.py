import io
import logging
from datetime import date, datetime, timedelta
import discord
from discord import app_commands
from discord.ext import commands, tasks

from src.config import Config
from src.database import Database

logger = logging.getLogger("chabeille.cogs.members")


def normalize_date(date_str: str | None) -> str | None:
    """Valide et convertit une date en format ISO AAAA-MM-JJ.
    
    Supporte AAAA-MM-JJ, JJ/MM/AAAA et JJ-MM-AAAA.
    """
    if not date_str or not date_str.strip():
        return datetime.now().strftime("%Y-%m-%d")

    clean_str = date_str.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(clean_str, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def user_has_role(member: discord.Member, role_name: str) -> bool:
    """Vérifie si un membre possède un rôle (insensible à la casse) ou est administrateur."""
    if member.guild_permissions.administrator:
        return True
    target = role_name.strip().lower()
    return any(role.name.strip().lower() == target for role in member.roles)


def find_role(guild: discord.Guild, role_name: str) -> discord.Role | None:
    """Cherche un rôle du serveur par nom (insensible à la casse)."""
    if not role_name:
        return None
    target = role_name.strip().lower()
    return discord.utils.find(lambda r: r.name.strip().lower() == target, guild.roles)


def membership_end_date(last_date: str | None, duration_days: int) -> date | None:
    """Date à laquelle une adhésion expire (premier jour où elle n'est plus valable)."""
    if not last_date:
        return None
    try:
        start = datetime.strptime(last_date, "%Y-%m-%d").date()
    except ValueError:
        return None
    return start + timedelta(days=duration_days)


def is_membership_active(last_date: str | None, duration_days: int, today: date | None = None) -> bool:
    """Vrai si la dernière adhésion est encore valable aujourd'hui."""
    end = membership_end_date(last_date, duration_days)
    if end is None:
        return False
    return (today or date.today()) < end


def member_is_active(data: dict | None, duration_days: int, today: date | None = None) -> bool:
    """Vrai si une fiche de la base correspond à une adhésion en cours (ni expirée, ni dé-membrée)."""
    if not data or data.get("ended_at"):
        return False
    return is_membership_active(data.get("last_membership_date"), duration_days, today)


def compute_role_changes(member, active: bool, membre_role, visiting_role, manage_membre: bool) -> tuple[list, list]:
    """Calcule les rôles à ajouter et à retirer pour qu'une personne ait les bons rôles.

    - adhésion en cours : rôle Membre (si géré par le bot), pas de rôle visiting ;
    - sinon : rôle visiting, pas de rôle Membre (si géré par le bot).
    """
    to_add, to_remove = [], []
    if active:
        if manage_membre and membre_role and membre_role not in member.roles:
            to_add.append(membre_role)
        if visiting_role and visiting_role in member.roles:
            to_remove.append(visiting_role)
    else:
        if visiting_role and visiting_role not in member.roles:
            to_add.append(visiting_role)
        if manage_membre and membre_role and membre_role in member.roles:
            to_remove.append(membre_role)
    return to_add, to_remove


def find_non_members(guild_members, active_ids: set[str]) -> list:
    """Retourne les comptes humains du serveur sans adhésion en cours, triés par nom affiché."""
    non_members = [
        m for m in guild_members
        if not m.bot and str(m.id) not in active_ids
    ]
    return sorted(non_members, key=lambda m: m.display_name.lower())


class MembersCog(commands.Cog, name="Gestion des membres"):
    def __init__(self, bot: commands.Bot, db: Database, config: Config):
        self.bot = bot
        self.db = db
        self.config = config

    # ------------------------------------------------------------------
    # Commande /member
    # ------------------------------------------------------------------
    @app_commands.command(
        name="member",
        description="Ajouter un membre ou enregistrer un renouvellement d'adhésion (rôle bureau requis)",
    )
    @app_commands.describe(
        user="Le compte Discord du membre",
        full_name="Le nom complet du membre (ex: John Doe)",
        date="Date de membrage au format AAAA-MM-JJ ou JJ/MM/AAAA (optionnel, aujourd'hui par défaut)",
    )
    async def member(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        full_name: str,
        date: str | None = None,
    ):
        # Vérification du contexte de serveur
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "❌ Cette commande doit être exécutée au sein d'un serveur Discord.",
                ephemeral=True,
            )
            return

        # Vérification du rôle bureau
        if not user_has_role(interaction.user, self.config.role_bureau):
            await interaction.response.send_message(
                f"❌ Vous n'avez pas la permission d'exécuter cette commande. Rôle requis : **{self.config.role_bureau}**.",
                ephemeral=True,
            )
            return

        # Validation de la date
        membership_date = normalize_date(date)
        if membership_date is None:
            await interaction.response.send_message(
                "❌ Format de date invalide. Utilisez le format `AAAA-MM-JJ` (ex: `2026-09-01`) ou `JJ/MM/AAAA` (ex: `01/09/2026`).",
                ephemeral=True,
            )
            return

        cleaned_full_name = full_name.strip()
        if not cleaned_full_name:
            await interaction.response.send_message(
                "❌ Le nom complet ne peut pas être vide.",
                ephemeral=True,
            )
            return

        # Enregistrement dans SQLite
        try:
            result = await self.db.add_or_renew_member(
                discord_id=str(user.id),
                username=str(user),
                full_name=cleaned_full_name,
                membership_date=membership_date,
                registered_by=str(interaction.user.id),
            )
        except Exception as exc:
            logger.exception("Erreur lors de l'enregistrement en base de données : %s", exc)
            await interaction.response.send_message(
                "❌ Une erreur interne est survenue lors de l'enregistrement en base de données.",
                ephemeral=True,
            )
            return

        # Mise à jour des rôles Discord (Membre / visiting) selon l'adhésion
        try:
            member_data = await self.db.get_member(str(user.id))
            active = member_is_active(member_data, self.config.membership_duration_days)
            role_report = await self.apply_roles(
                user, active, reason=f"Adhésion enregistrée par {interaction.user} via /member"
            )
            role_status_msg = "\n".join(role_report) or "Rôles déjà à jour"
            if not active:
                role_status_msg += "\n⚠️ Cette adhésion est déjà expirée"
        except Exception as err:
            logger.exception("Erreur lors de la mise à jour des rôles : %s", err)
            role_status_msg = f"⚠️ Erreur lors de la mise à jour des rôles : {err}"

        # Construction de l'embed de confirmation
        title = "🔄 Adhésion renouvelée" if result["is_renewal"] else "✅ Nouveau membre enregistré"
        color = discord.Color.green() if not result["is_renewal"] else discord.Color.blue()

        embed = discord.Embed(title=title, color=color, timestamp=datetime.now())
        embed.add_field(name="Membre Discord", value=f"{user.mention} (`{user}`)", inline=True)
        embed.add_field(name="ID Discord", value=f"`{user.id}`", inline=True)
        embed.add_field(name="Nom complet", value=cleaned_full_name, inline=False)
        embed.add_field(name="Date de membrage", value=membership_date, inline=True)
        embed.add_field(name="Rôle serveur", value=role_status_msg, inline=True)
        embed.set_footer(text=f"Enregistré par {interaction.user.display_name}")

        await interaction.response.send_message(embed=embed)

    # ------------------------------------------------------------------
    # Commande /info
    # ------------------------------------------------------------------
    @app_commands.command(
        name="info",
        description="Recevoir par message privé ses informations et sa date de membrage (rôle Membre requis)",
    )
    @app_commands.describe(
        user="Membre dont vous souhaitez consulter les informations (optionnel, vous-même par défaut)",
    )
    async def info(
        self,
        interaction: discord.Interaction,
        user: discord.Member | None = None,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "❌ Cette commande doit être exécutée au sein d'un serveur Discord.",
                ephemeral=True,
            )
            return

        # Accessible aux personnes ayant le rôle "Membre" ou "bureau"
        has_member_perm = user_has_role(interaction.user, self.config.role_membre)
        has_bureau_perm = user_has_role(interaction.user, self.config.role_bureau)

        if not (has_member_perm or has_bureau_perm):
            await interaction.response.send_message(
                f"❌ Vous n'avez pas la permission d'exécuter cette commande. Rôle requis : **{self.config.role_membre}**.",
                ephemeral=True,
            )
            return

        target_user = user or interaction.user
        target_id = str(target_user.id)

        try:
            data = await self.db.get_member(target_id)
        except Exception as exc:
            logger.exception("Erreur lors de la lecture en base de données : %s", exc)
            await interaction.response.send_message(
                "❌ Une erreur interne est survenue lors de la récupération des données.",
                ephemeral=True,
            )
            return

        if not data:
            target_label = "votre profil" if target_user.id == interaction.user.id else f"le membre {target_user.mention}"
            await interaction.response.send_message(
                f"ℹ️ Aucune information de membrage trouvée pour {target_label}.",
                ephemeral=True,
            )
            return

        # Formatage de l'historique
        history_list = data.get("history", [])
        if history_list:
            history_text = "\n".join(
                f"• **{h['membership_date']}** (enregistré le {h['created_at'][:10]})"
                for h in history_list[:5]
            )
            if len(history_list) > 5:
                history_text += f"\n*... et {len(history_list) - 5} autre(s) adhésion(s)*"
        else:
            history_text = f"• **{data['last_membership_date']}**"

        embed = discord.Embed(
            title="📋 Informations d'adhésion",
            color=discord.Color.gold(),
            timestamp=datetime.now(),
        )
        embed.set_thumbnail(url=target_user.display_avatar.url)
        embed.add_field(name="Nom complet", value=data["full_name"], inline=False)
        embed.add_field(name="Compte Discord", value=f"{target_user.mention} (`{data['username']}`)", inline=True)
        embed.add_field(name="ID Discord", value=f"`{data['discord_id']}`", inline=True)
        embed.add_field(name="Dernière date de membrage", value=f"📅 **{data['last_membership_date']}**", inline=False)
        end = membership_end_date(data["last_membership_date"], self.config.membership_duration_days)
        if data.get("ended_at"):
            status = f"❌ Dé-membré le {data['ended_at'][:10]}"
        elif end is None:
            status = "❓ Inconnu"
        elif date.today() < end:
            status = f"✅ En cours (expire le {end.isoformat()})"
        else:
            status = f"❌ Expirée depuis le {end.isoformat()}"
        embed.add_field(name="Statut de l'adhésion", value=status, inline=False)
        embed.add_field(name="Historique des adhésions", value=history_text, inline=False)
        embed.set_footer(text=f"Serveur : {interaction.guild.name}")

        # Envoi en message privé
        try:
            await interaction.user.send(embed=embed)
            await interaction.response.send_message(
                "📩 Vos informations de membrage vous ont été envoyées en message privé !",
                ephemeral=True,
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "⚠️ Impossible de vous envoyer un message privé. Veuillez autoriser les MP provenant des membres de ce serveur dans vos paramètres Discord.",
                ephemeral=True,
            )
        except Exception as err:
            logger.exception("Erreur lors de l'envoi du MP : %s", err)
            await interaction.response.send_message(
                f"⚠️ Une erreur est survenue lors de l'envoi du message privé : {err}",
                ephemeral=True,
            )

    # ------------------------------------------------------------------
    # Commande /export
    # ------------------------------------------------------------------
    @app_commands.command(
        name="export",
        description="Exporter l'ensemble de la base de données des membres (CSV et SQLite, rôle bureau requis)",
    )
    async def export(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "❌ Cette commande doit être exécutée au sein d'un serveur Discord.",
                ephemeral=True,
            )
            return

        # Vérification du rôle bureau
        if not user_has_role(interaction.user, self.config.role_bureau):
            await interaction.response.send_message(
                f"❌ Vous n'avez pas la permission d'exporter la base de données. Rôle requis : **{self.config.role_bureau}**.",
                ephemeral=True,
            )
            return

        # Différer la réponse car l'export peut prendre quelques instants
        await interaction.response.defer(ephemeral=True)

        try:
            today_str = datetime.now().strftime("%Y-%m-%d")

            # 1. Génération du fichier CSV
            csv_str = await self.db.export_csv()
            # Encodage UTF-8 avec BOM pour assurer l'ouverture directe dans Microsoft Excel
            csv_bytes = csv_str.encode("utf-8-sig")
            csv_file = discord.File(
                fp=io.BytesIO(csv_bytes),
                filename=f"membres_{today_str}.csv",
            )

            # 2. Fichier SQLite brut
            db_bytes = self.db.get_db_file_bytes()
            files_to_send = [csv_file]
            if db_bytes:
                db_file = discord.File(
                    fp=io.BytesIO(db_bytes),
                    filename=f"members_{today_str}.db",
                )
                files_to_send.append(db_file)

            members_list = await self.db.get_all_members()
            total_members = len(members_list)

            await interaction.followup.send(
                content=(
                    f"📊 **Export de la base de données** ({total_members} membre(s) enregistré(s)) :\n"
                    f"• Fichier CSV (ouvrable dans Excel/LibreOffice/Google Sheets)\n"
                    f"• Fichier SQLite `.db` (sauvegarde brute)\n\n"
                    f"🔒 *Ce message est éphémère et visible uniquement par vous pour des raisons de confidentialité.*"
                ),
                files=files_to_send,
                ephemeral=True,
            )
        except Exception as exc:
            logger.exception("Erreur lors de l'export des données : %s", exc)
            await interaction.followup.send(
                content=f"❌ Erreur lors de l'export : {exc}",
                ephemeral=True,
            )

    # ------------------------------------------------------------------
    # Commande /demembrer
    # ------------------------------------------------------------------
    @app_commands.command(
        name="demembrer",
        description="Mettre fin à l'adhésion d'un membre, ses informations restent dans la base (rôle bureau requis)",
    )
    @app_commands.describe(user="Le compte Discord de la personne à dé-membrer")
    async def demembrer(self, interaction: discord.Interaction, user: discord.User):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "❌ Cette commande doit être exécutée au sein d'un serveur Discord.",
                ephemeral=True,
            )
            return

        if not user_has_role(interaction.user, self.config.role_bureau):
            await interaction.response.send_message(
                f"❌ Vous n'avez pas la permission d'exécuter cette commande. Rôle requis : **{self.config.role_bureau}**.",
                ephemeral=True,
            )
            return

        try:
            data = await self.db.get_member(str(user.id))
            if not data:
                await interaction.response.send_message(
                    f"ℹ️ {user.mention} n'est pas enregistré(e) dans la base, il n'y a rien à faire.",
                    ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return
            if not member_is_active(data, self.config.membership_duration_days):
                await interaction.response.send_message(
                    f"ℹ️ {user.mention} (**{data['full_name']}**) n'a déjà plus d'adhésion en cours.",
                    ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return

            await self.db.end_membership(str(user.id), ended_by=str(interaction.user.id))
        except Exception as exc:
            logger.exception("Erreur lors du dé-membrage : %s", exc)
            await interaction.response.send_message(
                "❌ Une erreur interne est survenue lors de la mise à jour de la base de données.",
                ephemeral=True,
            )
            return

        # Mise à jour des rôles si la personne est sur le serveur
        guild_member = interaction.guild.get_member(user.id)
        if guild_member:
            role_report = await self.apply_roles(
                guild_member, False, reason=f"Dé-membré(e) par {interaction.user} via /demembrer"
            )
            role_status_msg = "\n".join(role_report) or "Rôles déjà à jour"
        else:
            role_status_msg = "N'est plus sur le serveur"

        embed = discord.Embed(title="🚪 Adhésion terminée", color=discord.Color.red(), timestamp=datetime.now())
        embed.add_field(name="Membre Discord", value=f"{user.mention} (`{user}`)", inline=True)
        embed.add_field(name="Nom complet", value=data["full_name"], inline=True)
        embed.add_field(name="Rôle serveur", value=role_status_msg, inline=False)
        embed.set_footer(
            text=f"Par {interaction.user.display_name} · Les informations restent dans la base. /member pour ré-enregistrer."
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ------------------------------------------------------------------
    # Commande /non_membres
    # ------------------------------------------------------------------
    @app_commands.command(
        name="non_membres",
        description="Lister les personnes présentes sur le serveur sans adhésion en cours (rôle bureau requis)",
    )
    async def non_membres(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "❌ Cette commande doit être exécutée au sein d'un serveur Discord.",
                ephemeral=True,
            )
            return

        if not user_has_role(interaction.user, self.config.role_bureau):
            await interaction.response.send_message(
                f"❌ Vous n'avez pas la permission d'exécuter cette commande. Rôle requis : **{self.config.role_bureau}**.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        try:
            guild = interaction.guild
            # S'assurer que la liste complète des membres du serveur est en cache
            if not guild.chunked:
                await guild.chunk()

            active_ids = await self._active_member_ids()
            non_members = find_non_members(guild.members, active_ids)
        except Exception as exc:
            logger.exception("Erreur lors de la recherche des non-membres : %s", exc)
            await interaction.followup.send(
                content="❌ Une erreur interne est survenue lors de la récupération des données.",
                ephemeral=True,
            )
            return

        if not non_members:
            await interaction.followup.send(
                content="✅ Toutes les personnes présentes sur le serveur ont une adhésion en cours.",
                ephemeral=True,
            )
            return

        header = f"👥 **{len(non_members)} personne(s) présente(s) sur le serveur sans adhésion en cours :**\n"
        lines = [f"• {m.mention} (`{m}`)" for m in non_members]
        content = header + "\n".join(lines)

        if len(content) <= 2000:
            await interaction.followup.send(
                content=content,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        # Liste trop longue pour un message Discord : envoi en fichier
        today_str = datetime.now().strftime("%Y-%m-%d")
        file_text = "\n".join(f"{m.id};{m};{m.display_name}" for m in non_members)
        file = discord.File(
            fp=io.BytesIO(("ID Discord;Pseudo;Nom affiché\n" + file_text).encode("utf-8-sig")),
            filename=f"non_membres_{today_str}.csv",
        )
        await interaction.followup.send(
            content=header + "*Liste trop longue pour être affichée, voir le fichier joint.*",
            file=file,
            ephemeral=True,
        )

    # ------------------------------------------------------------------
    # Gestion des rôles Membre / visiting
    # ------------------------------------------------------------------
    async def _active_member_ids(self) -> set[str]:
        """IDs Discord des personnes dont l'adhésion est en cours."""
        states = await self.db.get_membership_states()
        return {
            discord_id
            for discord_id, state in states.items()
            if member_is_active(state, self.config.membership_duration_days)
        }

    async def apply_roles(self, member: discord.Member, active: bool, reason: str) -> list[str]:
        """Met les rôles Membre / visiting d'une personne en accord avec son adhésion.

        Retourne la liste des changements effectués (ou des erreurs), pour affichage.
        """
        membre_role = find_role(member.guild, self.config.role_membre)
        visiting_role = find_role(member.guild, self.config.role_visiting)
        to_add, to_remove = compute_role_changes(
            member,
            active,
            membre_role,
            visiting_role,
            manage_membre=self.config.auto_assign_member_role,
        )

        report: list[str] = []
        for role in to_add:
            try:
                await member.add_roles(role, reason=reason)
                report.append(f"Rôle **{role.name}** attribué")
            except Exception as err:
                logger.warning("Impossible d'attribuer le rôle '%s' à %s : %s", role.name, member, err)
                report.append(f"⚠️ Impossible d'attribuer le rôle **{role.name}** (vérifier les permissions du bot)")
        for role in to_remove:
            try:
                await member.remove_roles(role, reason=reason)
                report.append(f"Rôle **{role.name}** retiré")
            except Exception as err:
                logger.warning("Impossible de retirer le rôle '%s' à %s : %s", role.name, member, err)
                report.append(f"⚠️ Impossible de retirer le rôle **{role.name}** (vérifier les permissions du bot)")
        return report

    async def sync_guild_roles(self, guild: discord.Guild) -> int:
        """Synchronise les rôles de toutes les personnes du serveur. Retourne le nombre de personnes modifiées."""
        if not guild.chunked:
            await guild.chunk()
        active_ids = await self._active_member_ids()
        changed = 0
        for member in guild.members:
            if member.bot:
                continue
            active = str(member.id) in active_ids
            reason = "Adhésion en cours" if active else "Pas d'adhésion en cours (non membre ou adhésion expirée)"
            if await self.apply_roles(member, active, reason):
                changed += 1
        return changed

    @tasks.loop(hours=1)
    async def role_sync_loop(self) -> None:
        """Vérifie régulièrement les adhésions expirées et corrige les rôles."""
        for guild in self.bot.guilds:
            try:
                changed = await self.sync_guild_roles(guild)
                if changed:
                    logger.info("Synchronisation des rôles sur %s : %d personne(s) modifiée(s).", guild.name, changed)
            except Exception as exc:
                logger.exception("Erreur lors de la synchronisation des rôles sur %s : %s", guild.name, exc)

    @role_sync_loop.before_loop
    async def _before_role_sync(self) -> None:
        await self.bot.wait_until_ready()

    async def cog_load(self) -> None:
        self.role_sync_loop.start()

    async def cog_unload(self) -> None:
        self.role_sync_loop.cancel()

    # ------------------------------------------------------------------
    # Événement : arrivée d'une personne sur le serveur
    # ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Donne le rôle Membre si l'adhésion est en cours, sinon le rôle visiting."""
        if member.bot:
            return

        try:
            member_data = await self.db.get_member(str(member.id))
            active = member_is_active(member_data, self.config.membership_duration_days)
            if active:
                reason = f"Réattribution automatique : membre enregistré ({member_data.get('full_name')})"
            else:
                reason = "Arrivée d'une personne sans adhésion en cours"
            report = await self.apply_roles(member, active, reason)
            if report:
                logger.info("Arrivée de %s (%s) : %s", member, member.id, " ; ".join(report))
        except Exception as exc:
            logger.exception("Erreur lors du traitement de l'arrivée du membre %s : %s", member, exc)


async def setup(bot: commands.Bot):
    """Fonction de chargement du Cog."""
    db: Database = bot.db  # type: ignore
    config: Config = bot.config  # type: ignore
    await bot.add_cog(MembersCog(bot, db, config))
