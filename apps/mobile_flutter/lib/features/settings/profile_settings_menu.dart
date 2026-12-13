import 'package:flutter/material.dart';
import '../../core/network/api_models.dart';
import '../../core/theme/appearance_settings.dart';

class ProfileSettingsMenu extends StatelessWidget {
  const ProfileSettingsMenu({
    super.key,
    required this.profile,
    required this.premium,
    required this.onEditProfile,
    required this.onManagePremium,
    required this.onBlockedUsers,
    required this.onPushNotifications,
    required this.onAdminDashboard,
    required this.onLegalSupport,
    required this.onLogout,
    required this.onDeleteAccount,
  });

  final UserProfile? profile;
  final bool premium;
  final VoidCallback? onEditProfile;
  final VoidCallback onManagePremium;
  final VoidCallback onBlockedUsers;
  final VoidCallback onPushNotifications;
  final VoidCallback? onAdminDashboard;
  final VoidCallback onLegalSupport;
  final VoidCallback onLogout;
  final VoidCallback onDeleteAccount;

  @override
  Widget build(BuildContext context) {
    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(20, 12, 20, 24),
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                'Profile settings',
                style: Theme.of(context).textTheme.titleLarge,
              ),
              const SizedBox(height: 14),
              if (profile != null) ...[
                ListTile(
                  contentPadding: EdgeInsets.zero,
                  leading: const Icon(Icons.edit_outlined),
                  title: const Text('Edit profile'),
                  subtitle: Text('@${profile!.handle}'),
                  trailing: const Icon(Icons.chevron_right),
                  onTap: onEditProfile,
                ),
                const Divider(),
              ],
              ListTile(
                contentPadding: EdgeInsets.zero,
                leading: Icon(
                  premium ? Icons.verified : Icons.workspace_premium_outlined,
                ),
                title: Text(premium ? 'Premium active' : 'Manage premium'),
                subtitle: const Text('Forecast access and future upgrades'),
                trailing: const Icon(Icons.chevron_right),
                onTap: onManagePremium,
              ),
              const Divider(),
              const AppearanceSettingsTile(contentPadding: EdgeInsets.zero),
              const Divider(),
              ListTile(
                key: const ValueKey('push-notifications-settings'),
                contentPadding: EdgeInsets.zero,
                leading: const Icon(Icons.notifications_outlined),
                title: const Text('Push notifications'),
                subtitle: const Text('Surf alerts when TYDES is closed'),
                trailing: const Icon(Icons.chevron_right),
                onTap: onPushNotifications,
              ),
              const Divider(),
              ListTile(
                contentPadding: EdgeInsets.zero,
                leading: const Icon(Icons.block_outlined),
                title: const Text('Blocked surfers'),
                subtitle: const Text('View or unblock accounts'),
                trailing: const Icon(Icons.chevron_right),
                onTap: onBlockedUsers,
              ),
              const Divider(),
              if (onAdminDashboard != null) ...[
                ListTile(
                  contentPadding: EdgeInsets.zero,
                  leading: const Icon(Icons.admin_panel_settings_outlined),
                  title: const Text('Admin dashboard'),
                  subtitle: const Text('View registered TYDES accounts'),
                  trailing: const Icon(Icons.chevron_right),
                  onTap: onAdminDashboard,
                ),
                const Divider(),
              ],
              ListTile(
                contentPadding: EdgeInsets.zero,
                leading: const Icon(Icons.policy_outlined),
                title: const Text('Legal & support'),
                subtitle: const Text('Privacy, terms, safety, and contact'),
                trailing: const Icon(Icons.chevron_right),
                onTap: onLegalSupport,
              ),
              const Divider(),
              ListTile(
                contentPadding: EdgeInsets.zero,
                leading: const Icon(Icons.logout),
                title: const Text('Log out'),
                subtitle: const Text('Sign in with a different account'),
                onTap: onLogout,
              ),
              const Divider(),
              ListTile(
                contentPadding: EdgeInsets.zero,
                leading: Icon(
                  Icons.delete_forever_outlined,
                  color: Theme.of(context).colorScheme.error,
                ),
                title: Text(
                  'Delete account',
                  style: TextStyle(color: Theme.of(context).colorScheme.error),
                ),
                subtitle: const Text('Permanently delete your account'),
                onTap: onDeleteAccount,
              ),
            ],
          ),
        ),
      ),
    );
  }
}
