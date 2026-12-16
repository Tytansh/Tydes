import 'package:flutter/material.dart';
import 'community_page.dart' deferred as community;

class CommunityPage extends StatefulWidget {
  const CommunityPage({super.key});
  @override
  State<CommunityPage> createState() => _CommunityPageState();
}

class _CommunityPageState extends State<CommunityPage> {
  late Future<void> _loading = community.loadLibrary();
  @override
  Widget build(BuildContext context) => FutureBuilder<void>(
    future: _loading,
    builder: (context, snapshot) {
      if (snapshot.connectionState == ConnectionState.done &&
          !snapshot.hasError) {
        return community.CommunityPage();
      }
      return Scaffold(
        appBar: AppBar(title: const Text('Community')),
        body: Center(
          child: snapshot.hasError
              ? FilledButton(
                  onPressed: () =>
                      setState(() => _loading = community.loadLibrary()),
                  child: const Text('Retry loading Community'),
                )
              : const CircularProgressIndicator(strokeWidth: 2),
        ),
      );
    },
  );
}
