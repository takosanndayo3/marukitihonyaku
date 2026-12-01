
import os
import json
import asyncio
from pathlib import Path

import discord
from discord import app_commands
from dotenv import load_dotenv
import ollama

# =====================================
# 基本設定
# =====================================

load_dotenv()

TOKEN = os.getenv("TOKEN")

if not TOKEN:
    raise RuntimeError(".envにTOKENが設定されていません")

MODEL = "gemma3:4b"
CONFIG_FILE = Path("config.json")
WEBHOOK_NAME = "LocalTranslator"

# =====================================
# Discord設定
# =====================================

intents = discord.Intents.default()
intents.message_content = True

client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)

webhook_cache = {}

# =====================================
# 設定ファイル
# =====================================

def load_config():
    if not CONFIG_FILE.exists():
        return {}

    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        if not isinstance(data, dict):
            return {}

        # 旧バージョンの設定を移行
        for guild_id, old in list(data.items()):
            if isinstance(old, dict) and "rules" in old:
                continue

            if isinstance(old, dict) and old.get("source_channel_id"):
                data[guild_id] = {
                    "next_id": 2,
                    "rules": [{
                        "id": 1,
                        "source_channel_id": old["source_channel_id"],
                        "destination_channel_id": old.get("destination_channel_id"),
                        "language": old.get("language", "日本語")
                    }]
                }
            elif isinstance(old, dict) and old.get("channel_id"):
                # 以前の単一チャンネル設定は移行先不明のため
                # 自動翻訳ルールには変換しない
                data[guild_id] = {"next_id": 1, "rules": []}
            else:
                data[guild_id] = {"next_id": 1, "rules": []}

        return data

    except (json.JSONDecodeError, OSError):
        print("config.jsonを読み込めません。")
        return {}


def save_config():
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=4)


config = load_config()


def get_guild_data(guild_id):
    key = str(guild_id)

    if key not in config:
        config[key] = {
            "next_id": 1,
            "rules": []
        }

    return config[key]


# =====================================
# 翻訳処理
# =====================================

def translate_text(text, language):
    response = ollama.chat(
        model=MODEL,
        messages=[
            {
                "role": "system",
                "content": (
                    f"あなたは翻訳専門AIです。"
                    f"入力文章を{language}に翻訳してください。"
                    "翻訳結果だけを出力してください。"
                    "説明や補足は不要です。"
                )
            },
            {
                "role": "user",
                "content": text
            }
        ],
        options={"temperature": 0.2}
    )

    return response.message.content.strip()


# =====================================
# Webhook管理
# =====================================

async def get_webhook(channel):

    if channel.id in webhook_cache:
        return webhook_cache[channel.id]

    hooks = await channel.webhooks()

    for hook in hooks:
        if (
            hook.name == WEBHOOK_NAME
            and hook.user is not None
            and client.user is not None
            and hook.user.id == client.user.id
        ):
            webhook_cache[channel.id] = hook
            return hook

    hook = await channel.create_webhook(
        name=WEBHOOK_NAME
    )

    webhook_cache[channel.id] = hook

    return hook


async def cleanup_webhook(guild, channel_id):
    """そのチャンネルを使う翻訳設定がなければWebhookを削除"""

    still_used = False

    for guild_data in config.values():
        for rule in guild_data.get("rules", []):
            if rule.get("destination_channel_id") == channel_id:
                still_used = True
                break
        if still_used:
            break

    if still_used:
        return False

    channel = guild.get_channel(channel_id)

    if channel is None:
        return False

    try:
        hooks = await channel.webhooks()

        for hook in hooks:
            if (
                hook.name == WEBHOOK_NAME
                and hook.user is not None
                and client.user is not None
                and hook.user.id == client.user.id
            ):
                await hook.delete(reason="翻訳設定の解除")

        webhook_cache.pop(channel_id, None)
        return True

    except discord.HTTPException as e:
        print("Webhook削除エラー:", e)
        return False


# =====================================
# 管理者権限チェック
# =====================================

def is_manager(interaction):
    return (
        interaction.guild is not None
        and interaction.user.guild_permissions.manage_guild
    )


# =====================================
# 設定追加コマンド
# =====================================

@tree.command(
    name="設定",
    description="翻訳設定を追加します"
)
@app_commands.guild_only()
@app_commands.describe(
    source_channel="翻訳元チャンネル",
    destination_channel="翻訳先チャンネル",
    language="翻訳先の言語"
)
@app_commands.choices(
    language=[
        app_commands.Choice(name="日本語", value="日本語"),
        app_commands.Choice(name="英語", value="英語"),
        app_commands.Choice(name="韓国語", value="韓国語"),
        app_commands.Choice(name="中国語（簡体字）", value="中国語（簡体字）"),
        app_commands.Choice(name="中国語（繁体字）", value="中国語（繁体字）"),
        app_commands.Choice(name="フランス語", value="フランス語"),
        app_commands.Choice(name="ドイツ語", value="ドイツ語"),
        app_commands.Choice(name="スペイン語", value="スペイン語"),
        app_commands.Choice(name="ポルトガル語", value="ポルトガル語"),
        app_commands.Choice(name="ロシア語", value="ロシア語"),
        app_commands.Choice(name="タイ語", value="タイ語"),
        app_commands.Choice(name="ベトナム語", value="ベトナム語"),
    ]
)
async def settings(
    interaction: discord.Interaction,
    source_channel: discord.TextChannel,
    destination_channel: discord.TextChannel,
    language: app_commands.Choice[str]
):

    if not is_manager(interaction):
        await interaction.response.send_message(
            "サーバー管理権限が必要です。",
            ephemeral=True
        )
        return

    if source_channel.id == destination_channel.id:
        await interaction.response.send_message(
            "翻訳元と翻訳先は別のチャンネルにしてください。",
            ephemeral=True
        )
        return

    # 同じ翻訳元から複数の翻訳先へ送信可能。
    # ただし同じ翻訳元・翻訳先の組み合わせの重複登録は防止する。
    guild_data = get_guild_data(interaction.guild_id)
    rules = guild_data["rules"]

    for rule in rules:
        if (
            rule["source_channel_id"] == source_channel.id
            and rule["destination_channel_id"] == destination_channel.id
        ):
            await interaction.response.send_message(
                "この翻訳元・翻訳先の組み合わせは既に登録されています。",
                ephemeral=True
            )
            return

    # Botの権限を確認
    bot_member = interaction.guild.me

    source_permissions = source_channel.permissions_for(bot_member)
    destination_permissions = destination_channel.permissions_for(bot_member)

    if not source_permissions.view_channel or not source_permissions.read_message_history:
        await interaction.response.send_message(
            "翻訳元チャンネルを見る権限とメッセージ履歴を読む権限が必要です。",
            ephemeral=True
        )
        return

    if not destination_permissions.view_channel:
        await interaction.response.send_message(
            "翻訳先チャンネルを見る権限が必要です。",
            ephemeral=True
        )
        return

    if not destination_permissions.manage_webhooks:
        await interaction.response.send_message(
            "翻訳先チャンネルにWebhookの管理権限が必要です。",
            ephemeral=True
        )
        return

    if not destination_permissions.send_messages:
        await interaction.response.send_message(
            "翻訳先チャンネルにメッセージ送信権限が必要です。",
            ephemeral=True
        )
        return

    # 設定IDを発行
    rule_id = guild_data["next_id"]
    guild_data["next_id"] += 1

    rules.append({
        "id": rule_id,
        "source_channel_id": source_channel.id,
        "destination_channel_id": destination_channel.id,
        "language": language.value
    })

    save_config()

    await interaction.response.send_message(
        f"翻訳設定を追加しました！\n\n"
        f"設定ID：**{rule_id}**\n"
        f"翻訳元：{source_channel.mention}\n"
        f"翻訳先：{destination_channel.mention}\n"
        f"翻訳言語：**{language.value}**\n\n"
        f"同じ翻訳元に、別の翻訳先・言語も追加できます。",
        ephemeral=True
    )


# =====================================
# 設定一覧コマンド
# =====================================

@tree.command(
    name="一覧",
    description="登録済みの翻訳設定を一覧表示します"
)
@app_commands.guild_only()
async def list_settings(interaction: discord.Interaction):

    guild_data = get_guild_data(interaction.guild_id)
    rules = guild_data["rules"]

    if not rules:
        await interaction.response.send_message(
            "翻訳設定は登録されていません。",
            ephemeral=True
        )
        return

    lines = ["**登録済みの翻訳設定**"]

    for rule in rules:
        source = interaction.guild.get_channel(
            rule["source_channel_id"]
        )
        destination = interaction.guild.get_channel(
            rule["destination_channel_id"]
        )

        source_name = source.mention if source else "不明"
        destination_name = destination.mention if destination else "不明"

        lines.append(
            f"\n**ID：{rule['id']}**\n"
            f"翻訳元：{source_name}\n"
            f"翻訳先：{destination_name}\n"
            f"言語：{rule['language']}"
        )

    text = "\n".join(lines)

    await interaction.response.send_message(
        text[:1900],
        ephemeral=True
    )


# =====================================
# 個別設定解除コマンド
# =====================================

@tree.command(
    name="解除",
    description="指定した翻訳設定を解除します"
)
@app_commands.guild_only()
@app_commands.describe(
    rule_id="解除する翻訳設定のID"
)
async def remove_setting(
    interaction: discord.Interaction,
    rule_id: int
):

    if not is_manager(interaction):
        await interaction.response.send_message(
            "サーバー管理権限が必要です。",
            ephemeral=True
        )
        return

    guild_data = get_guild_data(interaction.guild_id)
    rules = guild_data["rules"]

    target = next(
        (r for r in rules if r["id"] == rule_id),
        None
    )

    if target is None:
        await interaction.response.send_message(
            "その設定IDは見つかりません。",
            ephemeral=True
        )
        return

    destination_id = target["destination_channel_id"]

    rules.remove(target)
    save_config()

    await cleanup_webhook(
        interaction.guild,
        destination_id
    )

    await interaction.response.send_message(
        f"設定ID **{rule_id}** を解除しました。",
        ephemeral=True
    )


# =====================================
# 設定確認コマンド
# =====================================

@tree.command(
    name="確認",
    description="翻訳設定を確認します"
)
@app_commands.guild_only()
async def confirm(interaction: discord.Interaction):

    guild_data = get_guild_data(interaction.guild_id)
    rules = guild_data["rules"]

    if not rules:
        await interaction.response.send_message(
            "翻訳設定はありません。/設定 で追加してください。",
            ephemeral=True
        )
        return

    lines = ["**現在の翻訳設定**"]

    for rule in rules:
        source = interaction.guild.get_channel(
            rule["source_channel_id"]
        )
        destination = interaction.guild.get_channel(
            rule["destination_channel_id"]
        )

        lines.append(
            f"\nID：**{rule['id']}**\n"
            f"翻訳元：{source.mention if source else '不明'}\n"
            f"翻訳先：{destination.mention if destination else '不明'}\n"
            f"言語：**{rule['language']}**"
        )

    await interaction.response.send_message(
        "\n".join(lines)[:1900],
        ephemeral=True
    )


# =====================================
# サーバー全設定解除コマンド
# =====================================

@tree.command(
    name="全解除",
    description="このサーバーのすべての翻訳設定を解除します"
)
@app_commands.guild_only()
async def disable(interaction: discord.Interaction):

    if not is_manager(interaction):
        await interaction.response.send_message(
            "サーバー管理権限が必要です。",
            ephemeral=True
        )
        return

    guild_id = str(interaction.guild_id)
    guild_data = config.get(guild_id)

    if not guild_data or not guild_data["rules"]:
        await interaction.response.send_message(
            "翻訳設定はありません。",
            ephemeral=True
        )
        return

    # 使用していた翻訳先を記録
    destination_ids = {
        rule["destination_channel_id"]
        for rule in guild_data["rules"]
    }

    # 設定をすべて削除
    config[guild_id] = {
        "next_id": guild_data["next_id"],
        "rules": []
    }

    save_config()

    # 使われなくなったWebhookを削除
    for destination_id in destination_ids:
        await cleanup_webhook(
            interaction.guild,
            destination_id
        )

    await interaction.response.send_message(
        "このサーバーのすべての翻訳設定を解除しました。",
        ephemeral=True
    )


# =====================================
# 自動翻訳
# =====================================

@client.event
async def on_message(message):

    if message.author.bot or message.webhook_id is not None:
        return

    if message.guild is None:
        return

    # 文章・画像・動画のいずれもないメッセージは処理しない
    if not message.content.strip() and not message.attachments:
        return

    guild_data = config.get(str(message.guild.id))

    if not guild_data:
        return

    # 該当する翻訳元のルールを検索
    matching_rules = [
        rule for rule in guild_data.get("rules", [])
        if rule["source_channel_id"] == message.channel.id
    ]

    for rule in matching_rules:

        destination = message.guild.get_channel(
            rule["destination_channel_id"]
        )

        if destination is None:
            print("翻訳先チャンネルが見つかりません。")
            continue

        files = []
        try:
            # 文章がある場合だけ翻訳する（画像・動画だけの投稿にも対応）
            translated = ""
            if message.content.strip():
                translated = await asyncio.to_thread(
                    translate_text,
                    message.content,
                    rule["language"]
                )

            # 添付された画像・動画などを取得して転送用ファイルにする
            for attachment in message.attachments:
                files.append(await attachment.to_file())

            # 翻訳文も添付ファイルもない場合は送信しない
            if not translated and not files:
                continue

            # 訳文のみを投稿（原文・元メッセージへのリンクは付けない）
            webhook = await get_webhook(destination)
            await webhook.send(
                content=translated[:1950] if translated else None,
                files=files,
                username=message.author.display_name[:80],
                avatar_url=message.author.display_avatar.url,
                allowed_mentions=discord.AllowedMentions.none()
            )

        except discord.Forbidden:
            print("Webhookの権限がありません。")

        except discord.HTTPException as e:
            print("Discord送信エラー:", e)

        except Exception as e:
            print("翻訳・添付ファイル転送エラー:", repr(e))

        finally:
            # 転送後にファイルを閉じてメモリを解放
            for file in files:
                file.close()


# =====================================
# Bot起動
# =====================================

@client.event
async def on_ready():

    await tree.sync()

    print(f"Bot起動成功: {client.user}")
    print("複数サーバー・複数翻訳先・複数言語に対応しました。")
    print("自動翻訳を待機しています...")


client.run(TOKEN)
