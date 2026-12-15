import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'a51_rca_journal.dart';

/// Stored ZIP of the diagnostic directory. No network and no extra permissions.
abstract final class A51RcaExport {
  static const requiredNames = <String>[
    'device-profile.json',
    'app-build.json',
    'runtime-config.json',
    'model-integrity.json',
    'benchmark-results.json',
    'events.jsonl',
    'resource-samples.jsonl',
    'native-errors.log',
    'recovery-report.json',
    'summary.md',
  ];

  static File build(A51RcaJournal journal) {
    final files = <String, List<int>>{};
    for (final name in requiredNames) {
      if (name == 'events.jsonl') {
        files[name] = utf8.encode('${journal.eventLines().join('\n')}\n');
        continue;
      }
      if (name == 'summary.md') {
        files[name] = utf8.encode(_summary(journal));
        continue;
      }
      final path = File('${journal.directory.path}/$name');
      if (path.existsSync()) {
        files[name] = path.readAsBytesSync();
      } else {
        files[name] = utf8.encode(
          jsonEncode({'schema': A51RcaJournal.schema, 'status': 'absent'}),
        );
      }
    }
    final out = File('${journal.directory.path}/a51-diagnostic-report.zip');
    out.writeAsBytesSync(_storeZip(files), flush: true);
    return out;
  }

  static String _summary(A51RcaJournal journal) {
    final events = journal.eventLines();
    String? lastFailure;
    for (final line in events.reversed) {
      if (line.contains('"severity":"error"') ||
          line.contains('"severity":"warn"')) {
        lastFailure = line;
        break;
      }
    }
    return '''
# A51 diagnostic report

Schema: ${A51RcaJournal.schema}
Events: ${events.length}
Open run: ${journal.openRunId ?? 'none'}

Runtime comparison T04 (LiteRT-LM 0.20.2) is BLOCKED in this build.
The candidate library uses SONAME libLiteRtLm.so, the same name as production 0.14.0.

${lastFailure == null ? 'No warn or error event is in the local journal.' : 'Last warn or error:\n\n$lastFailure'}
''';
  }

  static Uint8List _storeZip(Map<String, List<int>> files) {
    final local = BytesBuilder();
    final central = BytesBuilder();
    var offset = 0;
    files.forEach((name, data) {
      final nameBytes = utf8.encode(name);
      final crc = _crc32(data);
      final header = BytesBuilder();
      header.add(_u32(0x04034b50));
      header.add(_u16(20));
      header.add(_u16(0));
      header.add(_u16(0));
      header.add(_u16(0));
      header.add(_u16(0));
      header.add(_u32(crc));
      header.add(_u32(data.length));
      header.add(_u32(data.length));
      header.add(_u16(nameBytes.length));
      header.add(_u16(0));
      header.add(nameBytes);
      local.add(header.toBytes());
      local.add(data);
      final centralHeader = BytesBuilder();
      centralHeader.add(_u32(0x02014b50));
      centralHeader.add(_u16(20));
      centralHeader.add(_u16(20));
      centralHeader.add(_u16(0));
      centralHeader.add(_u16(0));
      centralHeader.add(_u16(0));
      centralHeader.add(_u16(0));
      centralHeader.add(_u32(crc));
      centralHeader.add(_u32(data.length));
      centralHeader.add(_u32(data.length));
      centralHeader.add(_u16(nameBytes.length));
      centralHeader.add(_u16(0));
      centralHeader.add(_u16(0));
      centralHeader.add(_u16(0));
      centralHeader.add(_u16(0));
      centralHeader.add(_u32(0));
      centralHeader.add(_u32(offset));
      centralHeader.add(nameBytes);
      central.add(centralHeader.toBytes());
      offset += header.length + data.length;
    });
    final centralBytes = central.toBytes();
    final end = BytesBuilder();
    end.add(_u32(0x06054b50));
    end.add(_u16(0));
    end.add(_u16(0));
    end.add(_u16(files.length));
    end.add(_u16(files.length));
    end.add(_u32(centralBytes.length));
    end.add(_u32(offset));
    end.add(_u16(0));
    final out = BytesBuilder();
    out.add(local.toBytes());
    out.add(centralBytes);
    out.add(end.toBytes());
    return out.toBytes();
  }

  static int _crc32(List<int> data) {
    var crc = 0xffffffff;
    for (final byte in data) {
      crc ^= byte;
      for (var bit = 0; bit < 8; bit++) {
        final mask = -(crc & 1);
        crc = (crc >> 1) ^ (0xedb88320 & mask);
      }
    }
    return (crc ^ 0xffffffff) & 0xffffffff;
  }

  static List<int> _u16(int value) => [value & 0xff, (value >> 8) & 0xff];

  static List<int> _u32(int value) => [
    value & 0xff,
    (value >> 8) & 0xff,
    (value >> 16) & 0xff,
    (value >> 24) & 0xff,
  ];
}
