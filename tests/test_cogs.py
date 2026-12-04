import unittest
import discord
from unittest.mock import AsyncMock, MagicMock
from datetime import date
from src.cogs.members import (
    MembersCog,
    compute_role_changes,
    find_non_members,
    is_membership_active,
    member_is_active,
    normalize_date,
    user_has_role,
)
from src.config import Config


class TestCogHelpers(unittest.TestCase):
    def test_normalize_date(self):
        # Format ISO
        self.assertEqual(normalize_date("2026-09-01"), "2026-09-01")
        # Format JJ/MM/AAAA
        self.assertEqual(normalize_date("01/09/2026"), "2026-09-01")
        # Format JJ-MM-AAAA
        self.assertEqual(normalize_date("15-11-2026"), "2026-11-15")
        # Format invalide
        self.assertIsNone(normalize_date("date_invalide"))
        # None ou vide -> retourne aujourd'hui au format AAAA-MM-JJ
        today = normalize_date(None)
        self.assertIsNotNone(today)
        self.assertEqual(len(today), 10)

    def test_user_has_role(self):
        # Simuler un membre sans rôle bureau
        member = MagicMock()
        member.guild_permissions.administrator = False
        role1 = MagicMock()
        role1.name = "Membre"
        role2 = MagicMock()
        role2.name = "Visiteur"
        member.roles = [role1, role2]

        self.assertFalse(user_has_role(member, "bureau"))
        self.assertTrue(user_has_role(member, "Membre"))
        self.assertTrue(user_has_role(member, "membre"))  # Insensible à la casse

        # Simuler un membre avec rôle Bureau
        role_bureau = MagicMock()
        role_bureau.name = "Bureau"
        member.roles.append(role_bureau)
        self.assertTrue(user_has_role(member, "bureau"))

        # Simuler un administrateur
        admin_member = MagicMock()
        admin_member.guild_permissions.administrator = True
        admin_member.roles = []
        self.assertTrue(user_has_role(admin_member, "bureau"))


class TestOnMemberJoin(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = MagicMock()
        self.db = MagicMock()
        self.config = Config(
            discord_token="fake_token",
            guild_id=123,
            role_bureau="bureau",
            role_membre="Membre",
            auto_assign_member_role=True,
            db_path=MagicMock(),
            log_level="INFO",
        )
        self.cog = MembersCog(self.bot, self.db, self.config)

    async def test_on_member_join_reassigns_role_if_in_db(self):
        # Le membre est présent dans la base de données
        self.db.get_member = AsyncMock(return_value={
            "discord_id": "999",
            "full_name": "Jean Dupont",
            "last_membership_date": "2026-09-01",
        })

        member = MagicMock()
        member.id = 999
        member.bot = False
        member.guild.name = "Mon Serveur"
        role_membre = MagicMock()
        role_membre.name = "Membre"
        member.guild.roles = [role_membre]
        member.roles = []
        member.add_roles = AsyncMock()

        await self.cog.on_member_join(member)

        # Vérifie que le rôle a bien été réattribué
        member.add_roles.assert_called_once_with(
            role_membre,
            reason="Réattribution automatique : membre enregistré (Jean Dupont)",
        )

    async def test_on_member_join_gives_visiting_if_not_in_db(self):
        # La personne n'est PAS dans la base : elle reçoit le rôle visiting
        self.db.get_member = AsyncMock(return_value=None)

        member = MagicMock()
        member.id = 888
        member.bot = False
        role_membre = MagicMock()
        role_membre.name = "Membre"
        role_visiting = MagicMock()
        role_visiting.name = "Visiting"
        member.guild.roles = [role_membre, role_visiting]
        member.roles = []
        member.add_roles = AsyncMock()

        await self.cog.on_member_join(member)

        member.add_roles.assert_called_once_with(
            role_visiting,
            reason="Arrivée d'une personne sans adhésion en cours",
        )

    async def test_on_member_join_gives_visiting_if_membership_expired(self):
        # La personne est dans la base mais son adhésion date de plus d'un an
        self.db.get_member = AsyncMock(return_value={
            "discord_id": "777",
            "full_name": "Ancien Membre",
            "last_membership_date": "2020-09-01",
        })

        member = MagicMock()
        member.id = 777
        member.bot = False
        role_membre = MagicMock()
        role_membre.name = "Membre"
        role_visiting = MagicMock()
        role_visiting.name = "visiting"
        member.guild.roles = [role_membre, role_visiting]
        member.roles = []
        member.add_roles = AsyncMock()
        member.remove_roles = AsyncMock()

        await self.cog.on_member_join(member)

        member.add_roles.assert_called_once_with(
            role_visiting,
            reason="Arrivée d'une personne sans adhésion en cours",
        )
        member.remove_roles.assert_not_called()

    async def test_on_member_join_ignores_bots(self):
        self.db.get_member = AsyncMock(return_value=None)

        member = MagicMock()
        member.bot = True
        member.add_roles = AsyncMock()

        await self.cog.on_member_join(member)

        member.add_roles.assert_not_called()
        self.db.get_member.assert_not_called()


class TestFindNonMembers(unittest.TestCase):
    def _member(self, id_, name, bot=False):
        m = MagicMock()
        m.id = id_
        m.display_name = name
        m.bot = bot
        return m

    def test_find_non_members(self):
        alice = self._member(1, "alice")
        bob = self._member(2, "Bob")
        carol = self._member(3, "carol")
        robot = self._member(4, "robot", bot=True)

        result = find_non_members([carol, alice, bob, robot], {"1"})

        # alice est membre, le bot est ignoré, tri insensible à la casse
        self.assertEqual(result, [bob, carol])


class TestMembershipExpiry(unittest.TestCase):
    def test_is_membership_active(self):
        today = date(2026, 12, 4)
        self.assertTrue(is_membership_active("2026-09-01", 365, today))
        self.assertTrue(is_membership_active("2025-12-05", 365, today))
        self.assertFalse(is_membership_active("2025-12-04", 365, today))  # expire ce jour
        self.assertTrue(is_membership_active("2027-01-01", 365, today))  # date future
        self.assertFalse(is_membership_active(None, 365, today))
        self.assertFalse(is_membership_active("pas une date", 365, today))

    def test_member_is_active(self):
        today = date(2026, 12, 4)
        self.assertTrue(member_is_active({"last_membership_date": "2026-09-01", "ended_at": None}, 365, today))
        self.assertFalse(
            member_is_active({"last_membership_date": "2026-09-01", "ended_at": "2026-11-01T10:00"}, 365, today)
        )
        self.assertFalse(member_is_active(None, 365, today))


class TestDemembrer(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = MagicMock()
        self.config = Config(
            discord_token="fake_token",
            guild_id=123,
            role_bureau="bureau",
            role_membre="Membre",
            auto_assign_member_role=True,
            db_path=MagicMock(),
            log_level="INFO",
        )
        self.cog = MembersCog(MagicMock(), self.db, self.config)

        self.role_membre = MagicMock()
        self.role_membre.name = "Membre"
        self.role_visiting = MagicMock()
        self.role_visiting.name = "visiting"

        self.target = MagicMock()
        self.target.id = 42
        self.target.roles = [self.role_membre]
        self.target.add_roles = AsyncMock()
        self.target.remove_roles = AsyncMock()
        self.target.guild.roles = [self.role_membre, self.role_visiting]

        self.interaction = MagicMock()
        self.interaction.user = MagicMock(spec=discord.Member)
        self.interaction.user.guild_permissions.administrator = True
        self.interaction.user.id = 1
        self.interaction.guild.get_member.return_value = self.target
        self.interaction.response.send_message = AsyncMock()

    async def test_demembrer_ends_membership_and_swaps_roles(self):
        today = date.today().isoformat()
        self.db.get_member = AsyncMock(return_value={
            "discord_id": "42", "full_name": "Jean Dupont", "last_membership_date": today, "ended_at": None,
        })
        self.db.end_membership = AsyncMock(return_value=True)

        await self.cog.demembrer.callback(self.cog, self.interaction, self.target)

        self.db.end_membership.assert_awaited_once_with("42", ended_by="1")
        self.target.add_roles.assert_awaited_once()
        self.assertIs(self.target.add_roles.call_args.args[0], self.role_visiting)
        self.target.remove_roles.assert_awaited_once()
        self.assertIs(self.target.remove_roles.call_args.args[0], self.role_membre)

    async def test_demembrer_unknown_person_does_nothing(self):
        self.db.get_member = AsyncMock(return_value=None)
        self.db.end_membership = AsyncMock()

        await self.cog.demembrer.callback(self.cog, self.interaction, self.target)

        self.db.end_membership.assert_not_called()
        self.target.add_roles.assert_not_called()


class TestComputeRoleChanges(unittest.TestCase):
    def setUp(self):
        self.membre = MagicMock(name="Membre")
        self.visiting = MagicMock(name="visiting")

    def _person(self, *roles):
        p = MagicMock()
        p.roles = list(roles)
        return p

    def test_active_gets_membre_loses_visiting(self):
        add, remove = compute_role_changes(self._person(self.visiting), True, self.membre, self.visiting, True)
        self.assertEqual(add, [self.membre])
        self.assertEqual(remove, [self.visiting])

    def test_inactive_gets_visiting_loses_membre(self):
        add, remove = compute_role_changes(self._person(self.membre), False, self.membre, self.visiting, True)
        self.assertEqual(add, [self.visiting])
        self.assertEqual(remove, [self.membre])

    def test_already_correct_changes_nothing(self):
        self.assertEqual(
            compute_role_changes(self._person(self.membre), True, self.membre, self.visiting, True), ([], [])
        )
        self.assertEqual(
            compute_role_changes(self._person(self.visiting), False, self.membre, self.visiting, True), ([], [])
        )

    def test_membre_untouched_when_not_managed(self):
        add, remove = compute_role_changes(self._person(self.membre), False, self.membre, self.visiting, False)
        self.assertEqual(add, [self.visiting])
        self.assertEqual(remove, [])


if __name__ == "__main__":
    unittest.main()
