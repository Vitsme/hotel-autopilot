# Hotel Autopilot

A Python program that runs a small pretend hotel (20 rooms, 4 floors) for a day through its API.
It gives guests rooms, sends cleaners and the repair person, answers messages, and reacts when
something goes wrong. A person can step in at any time.

## The business problem

A small front desk has to watch arrivals, dirty rooms, repairs and guest messages at the same time.
Things get missed when it is busy. This program does the routine work, puts urgent things first,
and passes refunds and safety problems to a manager.

## How to run it

You need Python 3.8 or newer. There is nothing else to install.

```
python hotel.py
```

The first time, it asks for your hotel key and saves it in `key.txt`. That file is in `.gitignore`
and must never be shared. You can also set the key in an environment variable called `HOTEL_KEY`.

Then start a day on the interview page. The program waits until the day begins.

## How it works

About once a second, the program:

1. **Reads new events**, such as arrivals, cancellations, messages and notices.
2. **Reads the rooms** and, every few hotel minutes, all pages of the booking report.
3. **Answers messages**, safety problems first. Refund and safety messages are escalated.
   It never promises money back.
4. **Plans the rooms.** It compares every waiting or expected guest with every room and finds the
   best overall match (the Hungarian algorithm), instead of giving out rooms one at a time.
5. **Sends cleaners**, starting with rooms that are needed soonest.
6. **Sends the repair person**, with dangerous problems first.

### Choosing a room

| Rule | Treatment |
|---|---|
| Big enough, step-free guests on floor 1, room not closed | Must be met |
| Ready when the guest arrives | Very important |
| Guest comments (floor, room number, near another guest) | Important |
| Not wasting large rooms on small bookings | Preferred |

### Dealing with an old, unreliable system

- Stays under 5 requests a second, and retries timeouts and "not responding" errors.
- Trusts live events over the hourly booking report, which can be out of date.
- Handles repeated events and events that arrive in the wrong order.
- Does not act if it could not read the current rooms.
- Reads times written in different ways, such as `14:30` and `2:30pm`.

### When something goes wrong

The program reads the notice, shows what it understood, and acts: for example, it stops using
certain rooms and moves their guests. If it does not understand, it says so and asks for a person.
Type `help` while it is running to see the manual commands (`block`, `assign`, `clean`, `repair`...).

### Reviewing messages

Each guest message waits up to 18 hotel minutes so a reviewer can correct how it was understood.
If nobody does, the program answers by itself.

## Results

| Run | Score | Notes |
|---|---|---|
| Practice 1 | 96 / 100 | Restarted once to load fixes; one repair sent by hand |
| Practice 2 | 100 / 100 | Fully automatic |
| Final run | 97 / 100 | AI assistant (Claude) reviewed messages live |

In the final run the rules alone misread several messages and the notice: they closed floor 3 when the
notice meant the floor *above* it. Claude corrected these during the run using the manual commands.
One guest had already been moved for no reason. The floor mistake is now fixed in the code.

## Tech choices

- **Python, standard library only:** easy to run on any computer, with nothing to install.
- **Clear rules inside the program:** fast, free, predictable and easy to check. The final run showed
  their limit: unusual wording needs an AI model or a person to review it.
- **A log of every run** in `logs/`, used to find mistakes after each practice day.

## Limitations

- Messages are read using key words, so unusual wording can be misunderstood. Common words in
  Spanish, French, German, Italian and Portuguese are supported, but replies are in English.
- Some notices will still need a person.

## How it was built

The code was written with an AI assistant (Claude), tested on practice days, and improved using
the mistakes found in the logs.
