import 'package:flutter/material.dart';

/// Restores both the tile and its lazy children after a scrolling list evicts
/// them. Keeping only ExpansionTile's state loses the separate lazy-build flag.
class RememberedExpansionTile extends StatefulWidget {
  const RememberedExpansionTile({
    required PageStorageKey<String> super.key,
    required this.title,
    required this.subtitle,
    required this.childrenBuilder,
  });

  final Widget title;
  final Widget subtitle;
  final List<Widget> Function() childrenBuilder;

  @override
  State<RememberedExpansionTile> createState() =>
      _RememberedExpansionTileState();
}

class _RememberedExpansionTileState extends State<RememberedExpansionTile> {
  bool _expanded = false;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _expanded =
        PageStorage.maybeOf(context)?.readState(context) as bool? ?? false;
  }

  @override
  Widget build(BuildContext context) => ExpansionTile(
    initiallyExpanded: _expanded,
    onExpansionChanged: (value) => setState(() => _expanded = value),
    title: widget.title,
    subtitle: widget.subtitle,
    childrenPadding: const EdgeInsets.only(bottom: 6),
    children: _expanded ? widget.childrenBuilder() : const [],
  );
}
