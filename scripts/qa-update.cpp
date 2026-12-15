// SPDX-License-Identifier: GPL-2.0-or-later
// Test-only adapter for the unmodified Rev. 2 selector and verifier.
#include <QCoreApplication>
#include <QJsonDocument>
#include <QNetworkAccessManager>
#include <QNetworkReply>
#include <QNetworkProxy>
#include <QEventLoop>
#include <QSaveFile>
#include <QTimer>
#include "rev2.h"

int main(int argc, char **argv)
{
    QCoreApplication app(argc, argv);
    const auto args = app.arguments();
    if (args.size() != 4)
        return 1;
    const QString base = u"http://127.0.0.1:"_s + args[1];
    QNetworkAccessManager manager;
    manager.setProxy(QNetworkProxy::NoProxy);
    const auto fetch = [&](const QString &path)
    {
        auto *reply = manager.get(QNetworkRequest {QUrl {base + path}});
        QEventLoop loop;
        QObject::connect(reply, &QNetworkReply::finished, &loop, &QEventLoop::quit);
        QTimer::singleShot(30000, reply, &QNetworkReply::abort);
        loop.exec();
        return reply->error() == QNetworkReply::NoError ? reply->readAll() : QByteArray();
    };
    const auto releases = QJsonDocument::fromJson(fetch(u"/releases"_s)).array();
    const CustomUpdate::Version current {5, 3, 1};
    static_assert(CustomUpdate::BUILD_REVISION == 2);
    const auto installer = CustomUpdate::select(releases, current, args[2], CustomUpdate::BUILD_REVISION);
    if (installer.error || installer.revision != 3 || !(installer.version == current))
        return 2;
    if (CustomUpdate::select(releases, current, args[2], 3).version.isValid())
        return 3;
    const auto bytes = fetch(QUrl(installer.url).path());
    if (bytes.size() != installer.size)
        return 4;
    if (!installer.verified(bytes))
        return 5;
    QSaveFile output(args[3] + u"/"_s + installer.name);
    if (!output.open(QIODevice::WriteOnly) || output.write(bytes) != bytes.size() || !output.commit())
        return 6;
    return 0;
}
