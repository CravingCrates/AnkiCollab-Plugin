# Getting Started - Subscriber

- [Getting Started - Subscriber](#getting-started---subscriber)
  - [Video Guide](#video-guide)
  - [Creating an Account](#creating-an-account)
  - [Downloading the Addon](#downloading-the-addon)
  - [Logging in](#logging-in)
  - [Getting a Key](#getting-a-key)
  - [Adding the Key to Anki](#adding-the-key-to-anki)
  - [Suggesting Changes](#suggesting-changes)
    - [Card Content and Tags](#card-content-and-tags)
    - [New Cards](#new-cards)
    - [Following up on Suggestions](#following-up-on-suggestions)
  - [Downloading Updates](#downloading-updates)
    - [Update Decks Manually](#update-decks-manually)
    - [Update Decks Automatically](#update-decks-automatically)
  - [Customizing your Subscription](#customizing-your-subscription)

## Video Guide

If you prefer to watch a video, check out our latest Video Guide that walks you through the necessary steps to subscribe to a deck! Some menus may look slightly different in the current version.

[AnkiCollab Subscriber Tutorial - Collaboration on Anki Decks](https://youtu.be/F9oVTlPffeQ)

## Creating an Account

You'll need an account to use AnkiCollab. To create one, go to [AnkiCollab.com/signup](https://www.ankicollab.com/signup). You can choose any username and a password with at least 8 characters, no e-mail is required. Accounts are only required to prevent exploits and to help deck maintainers reference suggestion authors.

<img src="https://i.imgur.com/LVwfVhk.png" alt="The sign up page for AnkiCollab website" width="500"><br>AnkiCollab signup page

## Downloading the Addon

If you didn't install the Addon yet, go to the [AnkiWeb-Page](https://ankiweb.net/shared/info/1957538407), read through the info, copy the Addon's code and paste it in Anki (Tools → Addons → Get Add-ons...) to do so. Restart Anki to finish the install.

## Logging in

After you restarted Anki, ```AnkiCollab``` will appear as a menu item. Choose ```AnkiCollab → Login``` to connect Anki with the account you created on the website:

1. A window with a short code opens. Click **Approve in your browser**.
2. Sign in on the website if you aren't already, and check that the code matches the one shown in Anki.
3. Click **Approve** and return to Anki. You will be logged in automatically.

The code is valid for five minutes. If it expires, click **Get a new code**. If you prefer to enter your username and password in Anki, choose **Sign in with a password instead**.

If you use multiple Anki profiles, you need to log in on each of them separately.

After that, the **subscription key** is all you need!

The key will be a series of words separated by dashes. Example:

```txt
pip-item-hawaii-skylark-network-rugby
```

## Getting a Key

If you know a deck's maintainer, they can give you the subscription key to paste into AnkiCollab.
If you know the deck's name, but don't know the key, go to [AnkiCollab.com/Decks](https://www.ankicollab.com/decks).
On the right, you'll find a search box to help locate the deck. Decks that are set to unlisted by their maintainer do not show up here, you need to ask for the key instead.

![A blue arrow pointing a search box on the AnkiCollab website.](https://i.imgur.com/RJnAdEU.png)

Click **Copy Key** next to the deck to copy the subscription key. If you are signed in on the website, you can also click on the deck to see its description and notes. The subscription key will be on the top in blue, click it to copy it.

![A blue arrow point to a subscription key on the AnkiCollab website.](https://i.imgur.com/wx50dDa.png)

## Adding the Key to Anki

Open Anki and make sure you're logged in to AnkiCollab.

On the toolbar, click `AnkiCollab → Manage Subscriptions`.

![A cursor hovering over the Manage Subscriptions button on the AnkiCollab toolbar tab in Anki.](https://i.imgur.com/vC4fI5n.png)

This window will show all your current subscriptions.

![AnkiCollab's subscription window showing currently subscribed decks.](https://i.imgur.com/srz5ENz.png)

Add a new deck by pasting it into the box at the bottom and clicking **Add Subscription**.

![In the same window, with a new subscription key added.](https://i.imgur.com/gpBov9f.png)

You will be asked to confirm the download. Only subscribe to decks that you know and trust. After that, the window closes and the download starts. This may take a while for large decks.

The deck may not show up immediately! If you don't see the deck, click the Decks button at the top of the main Anki page to refresh the view.

![An arrow pointing to the "deck" button on the main page of Anki.](https://i.imgur.com/c5S0VrZ.png)

If you see the title of the deck pop up, you are ready to start reviewing!

If the maintainers of the deck collect statistics, you will be asked whether you want to share your review data with them. This is optional, and you can change your decision at any time. See the [FAQ](faq.md#general) for details.

## Suggesting Changes

### Card Content and Tags

Not every Anki deck is perfect — typos, content errors, strange formatting, or other issues might pop up. There might even be some errors in this very document that will get changed in the future!

One huge strength of AnkiCollab is the ability to let the maintainer know that there might be an issue with a deck.

**Note:** In this section, we'll be showing how to change a card's content within the fields, but the process is **identical** for tags.

Let's say you subscribe to a deck and find this card:

![An Anki card in the editor. The front reads "Biggest Animal in the World" and the back reads "Elephant."](https://i.imgur.com/wbKuRPj.png)

Sure, elephants are big, but you *know* that the biggest animal in the world is *actually* a Blue Whale.

After double-checking that you're correct, change the word Elephant to Blue Whale in the same manner you would edit a normal card.

Once you've edited the card, click the `AC: Suggest changes` button.

![A blue arrow pointing to the AnkiCollab button in the Anki editor window.](https://i.imgur.com/dE9uEOW.png)

A small window will pop up and ask you what type of change this is.

![A small pop up window with a dropdown box of various reasons for suggesting a change.](https://i.imgur.com/OhLwRH4.png)

In our case, let's choose **Content error**. You can also add a short explanation under **Details**, which helps the maintainer to understand your change. Next, click **Submit**.

You've now submitted your first change!

From the maintainer's point of view, they'll see a window like this:

![On the AnkiCollab website showing the maintainer's options for reviewing suggestions.](https://i.imgur.com/aZBo31A.png)

This page tells the maintainer what exactly was changed and why.

From here, they can accept or decline your suggestion. If accepted, everyone who subscribed to this deck will receive an update with your change.

If you changed several notes at once, select them in the *Browse* window (up to 2,000), right-click and choose `AnkiCollab: Bulk suggest notes`.

You are now ready to go into the AnkiCollab world and improve decks!

### New Cards

Some decks on AnkiCollab are unfinished, looking for people to contribute and finish them. In this case, you don't want to be *editing* cards, but *adding* new ones.

**Note:** Before you start adding cards, make sure you are adding them to the correct deck!

Let's say you subscribed to a Flower Identification deck, but they're missing the California Poppy. When adding the card, all you have to do is check the `Suggest on AnkiCollab` checkbox toward the bottom.

![Blue arrow pointing to the Suggest on AnkiCollab buttom at the bottom of the Add window.](https://i.imgur.com/HvJM2Fn.png)

After you click `Add`, the `Suggest Changes` window opens with *New card* selected, and you can add further details before submitting. Now you just need to wait for the maintainer to approve your card!

If you already added the card without checking the box, open it in the editor and click `AC: Suggest new note`.

### Following up on Suggestions

Choose `AnkiCollab → Notifications` to see whether your suggestions were accepted or declined, including any feedback from the maintainers. To see a summary of all your suggestions, choose `AnkiCollab → My Impact`.

You can also click the `Open` button next to the suggest button in the editor to open a note on the website.

## Downloading Updates

To download any changes or new content for your subscribed deck, you can manually update the decks at any time. By default, AnkiCollab also checks for updates automatically.

### Update Decks Manually

On the toolbar, click `AnkiCollab → Update Decks`.

<img src="https://i.imgur.com/EQ9xqlc.png" alt="A cursor hovering over the Update Decks button on the AnkiCollab toolbar tab in Anki" width="300">

This will retrieve any available updates for your subscription.

- If a changelog is available, you will be shown the changelog and asked if you want to **Install Update**, **Skip This Version**, or choose **Remind Me Later**.
- If there is no new changelog, but changes are available, they will be installed automatically.
- If there were no changes to the deck since your last update, you will be informed that you are up to date.
- If the maintainers removed notes from the deck, you can choose to keep them, delete them or review them in the browser first.

![A new update window showing a new update in AnkiCollab.](https://i.imgur.com/9uB5HMM.png)

### Update Decks Automatically

For new users, `Update Decks on startup` is turned on by default. If you used AnkiCollab before, your previous choice is kept.

When you start Anki, AnkiCollab checks for updates in the background. If you use AnkiWeb, the check waits until Anki has finished syncing, and while Anki stays open, it runs again after an AnkiWeb sync once 24 hours have passed.

- Updates without a changelog are installed in the background.
- If a changelog is available, it is shown to you as with a manual update.
- If Anki is busy or the update changes a notetype and would require a full AnkiWeb sync, you will only see a short hint to use `AnkiCollab → Update Decks` when you're ready.

If you don't want automatic updates, click `AnkiCollab → Settings`, uncheck `Update Decks on startup` and press `Save Settings`. To turn them on again, check the box.

<img src="https://i.imgur.com/4vr1YO0.png" alt="A cursor hovering over the Update Decks on startup button on the AnkiCollab toolbar tab in Anki" width="500">

## Customizing your Subscription

Under `AnkiCollab → Settings`, you can adjust how updates are handled for all your decks:

- **Automatically suspend new Cards**: New cards start suspended, so you can unsuspend them when you are ready to study them.
- **Do not move Cards automatically**: Cards stay in their current deck, even if the maintainer moves them to another subdeck.
- **Keep empty subdecks**: Empty subdecks are not deleted after an update.
- **Remember 'Suggest on AnkiCollab' state between sessions**: The checkbox in the Add window keeps its last state after a restart.
- **Show whether a card is on AnkiCollab during review**: A small label at the top of the card shows whether it is on AnkiCollab. In the browser, you can also add the **AnkiCollab** column, see the [FAQ](faq.md#subscriber).
- **Keyboard Shortcuts**: Set your own shortcuts for updating decks and suggesting multiple notes.

To change the settings of a single deck, click `AnkiCollab → Manage Subscriptions`, click the `···` button next to the deck and choose `Configure`. There, you can choose the local deck, a separate deck for new notes, and whether you want to share your review data.

If you want to keep your own content, see the [FAQ](faq.md#subscriber) for how to protect fields, tags and the styling of a notetype from updates.
