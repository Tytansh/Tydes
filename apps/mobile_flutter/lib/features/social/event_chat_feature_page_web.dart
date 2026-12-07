import 'package:flutter/material.dart';
import 'event_chat_page.dart' deferred as chat;

class EventChatPage extends StatefulWidget {
  const EventChatPage({super.key, required this.postId});
  final String postId;
  @override
  State<EventChatPage> createState() => _EventChatPageState();
}

class _EventChatPageState extends State<EventChatPage> {
  late Future<void> _loading = chat.loadLibrary();
  @override
  Widget build(BuildContext context) => FutureBuilder<void>(
    future: _loading,
    builder: (context, snapshot) {
      if (snapshot.connectionState == ConnectionState.done &&
          !snapshot.hasError) {
        return chat.EventChatPage(
          key: ValueKey(widget.postId),
          postId: widget.postId,
        );
      }
      return Scaffold(
        appBar: AppBar(title: const Text('Event group chat')),
        body: Center(
          child: snapshot.hasError
              ? FilledButton(
                  onPressed: () =>
                      setState(() => _loading = chat.loadLibrary()),
                  child: const Text('Retry loading chat'),
                )
              : const CircularProgressIndicator(strokeWidth: 2),
        ),
      );
    },
  );
}
