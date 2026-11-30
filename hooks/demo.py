# Use hooks to run command-line tools or custom scripts, automatically map response data for use in bbcode templates.
#
# This is a simple example demonstrating how data mapping works.


#print('C:\example\test.jpg')
#print('/user/home/ubuntu/file.tar.gz')
#print('Address: "https://www.example.com/path/file.zip"')
print("https://bbdrop.net/reference/keyboard-shortcuts/index.html#log-viewer")

print("""{
    "name": "France",
    "capital": "Paris",
    "population": 67364357,
    "area": 551695,
    "currency": "Euro",
    "languages": ["French"],
    "region": "Europe",
    "subregion": "Western Europe",
    "flag": "https://upload.wikimedia.org/wikipedia/commons/c/c3/Flag_of_France.svg"
}""")


# Map response data (JSON via stdout/stderr) back
# automatically for use in bbcode templates.
