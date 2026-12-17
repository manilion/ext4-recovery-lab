# Security and data safety

Run offline analysis under an unprivileged user in an isolated Linux environment. Treat disk images, journals and archives as untrusted input. Never point a write-capable experiment at a production disk or a mounted filesystem. Keep an independent backup. The tools do not recover from concurrent source modifications or guarantee protection against a malicious local user changing output-directory paths.

Do not attach actual images, delta archives, filesystem metadata dumps, private logs, torrent files or authentication details to public issues. Report vulnerabilities privately to the repository owner when a private channel is available, with a synthetic minimal fixture and affected version. The owner has not yet established a public disclosure policy or support commitment.
