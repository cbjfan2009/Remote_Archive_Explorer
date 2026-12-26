# Remote_Archive_Explorer
A python script to access zipped archives on servers like TorBox allowing individual file download through HTTP Range Requests using RemoteZip.

--Ever encounter a massive archive on TorBox or other CDNs, but you don't have space to download AND decompress?  Try this!--

1) install dependency RemoteZip
2) download this script 
3)  the script will ask:
     A) webdav mode or direct url mode
     B) if webdav (my preferred method), type the default address (ex. Https://webdav.torbox.app)
     C) then copy the full address (ex. "/[Team Kienzan] Dragon Ball Z Recut [480p][x264][V3]/[Team Kienzan] Dragon Ball Z Recut [480p][x264][V3].zip")
    D) next prompt is for credentials -> TorBox allows username "torbox" and password "your API Key."
4) after authentication, you can view the archive index and select individual files or ranges of files using a numbered index.
5) select your index or range, confirm you have space, then the files you want will be downloaded and decompressed locally!
