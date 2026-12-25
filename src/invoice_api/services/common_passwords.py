"""The passwords people choose most, checked without a network.

The breached-password service already knows these and many more, but it can be down and
the check then lets everything through. This short list is the floor that always holds.
Only passwords of the minimum length or more matter: shorter ones are refused anyway.
"""

COMMON_PASSWORDS = frozenset(
    """
    password password1 password12 password123 password1234 passw0rd p@ssw0rd p@ssword
    12345678 123456789 1234567890 12345678910 123123123 1q2w3e4r 1q2w3e4r5t 1qaz2wsx
    11111111 00000000 87654321 987654321 0987654321 qwertyui qwertyuiop qwerty123
    qwerty12 qwerty1234 qwertyuiop123 asdfghjk asdfghjkl zxcvbnm1 zxcvbnm123 abcd1234
    abc12345 abcdefgh abcdefg1 a1b2c3d4 letmein1 letmein123 welcome1 welcome12 welcome123
    admin123 administrator iloveyou iloveyou1 iloveyou123 sunshine sunshine1 princess
    princess1 football football1 baseball baseball1 basketball superman superman1 batman123
    trustno1 master123 monkey123 dragon123 shadow123 michael1 jennifer ashley12 bailey123
    changeme changeme1 changeme123 default123 test1234 testing123 guest1234 login123
    contrasena contrasena1 contrasena123 contraseña contraseña1 contraseña123 clave123
    clave1234 usuario123 123456abc 123abc123 qazwsxedc qazwsx123 zaq12wsx 1234qwer
    qwer1234 asdf1234 zxcv1234 q1w2e3r4 q1w2e3r4t5 pass1234 pass12345 passpass hello123
    hello1234 freedom1 whatever1 starwars1 pokemon1 internet1 computer1 corvette1 mustang1
    barcelona realmadrid atletico1 futbol123 messi1010 cristiano7 maria1234 carlos123
    """.split()
)
