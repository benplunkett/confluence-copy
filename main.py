from functools import partial
from itertools import repeat
import json
import logging
import os
import pdb
import shutil
import requests
import typer
from dotenv import load_dotenv
from requests.auth import HTTPBasicAuth
from typing_extensions import Annotated
from os import listdir
from os.path import isfile, join
from treelib import Node, Tree
from multiprocessing import Pool, cpu_count
from typing import Optional
from Page import Page


# init command line library
app = typer.Typer()

# configure logging
logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')

# load env file vars
load_dotenv()

SOURCE_CONFLUENCE_LINK = os.getenv('SOURCE_CONFLUENCE_LINK')
SOURCE_CONFLUENCE_USERNAME = os.getenv('SOURCE_CONFLUENCE_USERNAME')
SOURCE_CONFLUENCE_API_TOKEN = os.getenv('SOURCE_CONFLUENCE_API_TOKEN')
DESTINATION_CONFLUENCE_LINK = os.getenv('DESTINATION_CONFLUENCE_LINK')
DESTINATION_CONFLUENCE_USERNAME = os.getenv('DESTINATION_CONFLUENCE_USERNAME')
DESTINATION_CONFLUENCE_API_TOKEN = os.getenv(
    'DESTINATION_CONFLUENCE_API_TOKEN')


def get_page_details(page_id: str, url: str, username: str, pwd: str):
    """
        fetch page body using Confluence v2 API
    """
    logging.info("Reading Page Body of {} from {}".format(page_id, url))
    uri = "{}/api/v2/pages/{}?body-format=storage".format(
        url, page_id)
    response = requests.request(
        "GET", uri, auth=HTTPBasicAuth(username, pwd))
    if not response.status_code == 200:
        raise Exception("Failed to read page body", response.text)
    return response.json()


def update_page_body(page_id: str, source_page_details: dict, url: str, username: str, pwd: str):
    """
        Update page body using Confluence v2 API
    """
    version_comment = "confluence-copier: SourceURL: {}, SourcePageID: {}, SourcePageVersion: {}, SourceSpace: {}, SourcePageName: {}, User: {}".format(
        source_page_details['_links']['base'], source_page_details['id'], source_page_details['version']['number'], source_page_details['spaceId'], source_page_details['title'], username)

    logging.info("Updating body of the page {} on {}".format(page_id, url))

    destination_page_details = get_page_details(
        page_id, url, username, pwd)

    uri = "{}/api/v2/pages/{}".format(url, page_id)

    payload = {
        "id": page_id,
        "status": "current",
        "title": destination_page_details['title'],
        "ownerId": source_page_details['ownerId'],
        "body": {
            "value": source_page_details['body']['storage']['value'],
            "representation": "storage"
        },
        "version": {
            "number": destination_page_details['version']['number'] + 1,
            "message": version_comment
        }
    }

    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json'
    }

    response = requests.request(
        "PUT", uri, headers=headers, auth=HTTPBasicAuth(username, pwd), data=json.dumps(payload))
    if not response.status_code == 200:
        raise Exception("Failed to update page body", response.text)
    return True


def get_attachment_list(page_id: str, url: str, username: str, pwd: str):
    """
        fetch list of attachments per page using Confluence v2 API
    """
    logging.info("Read page attachments (image, GIF, Videos, file, etc) of {} from {}".format(
        page_id, url))

    attachments_uri = "{}/api/v2/pages/{}/attachments?limit=250".format(
        url, page_id)
    response = requests.request(
        "GET", attachments_uri, auth=HTTPBasicAuth(username, pwd))
    if not response.status_code == 200:
        raise Exception("Failed to read page attachments", response.text)
    return response.json()['results']


def download_file(attachment, temp_folder, page_id: str, url: str, username: str, pwd: str):
    logging.info(
        "Downloading attachment {} - {} from {}".format(attachment['id'], attachment['title'], attachment['downloadLink']))

    response = requests.request(
        "GET", url + attachment['downloadLink'], auth=HTTPBasicAuth(username, pwd), timeout=60)

    if not response.status_code == 200:
        logging.error("Could not download {} with id {}".format(
            attachment['title'], attachment['id']))
        logging.error(response.text)

    with open('{}/{}'.format(temp_folder, attachment['title']),
              'wb') as file:
        file.write(response.content)


def download_attachments(page_id: str, url: str, username: str, pwd: str):
    """
        Download page attachments using Confluence v2 API
    """

    attachments = get_attachment_list(page_id, url, username, pwd)

    logging.info("Found {} attachments for page {} on {}".format(
        len(attachments), page_id, url))

    if len(attachments) == 0:
        return

    temp_folder = "temp/{}".format(page_id)
    logging.info(
        "Downloading attachments to a temporary folder {}".format(temp_folder))
    os.makedirs(temp_folder, exist_ok=True)

    pool = Pool(1)

    pool.map(partial(download_file, temp_folder=temp_folder,
                     page_id=page_id, url=url, username=username, pwd=pwd), attachments)
    
    pool.close()
    pool.join()


def upload_attachments(folder_id, page_id: str, url: str, username: str, pwd: str):
    """
        Upload previously downloaded source attachments to destination page.
    """

    temp_folder = "temp/{}".format(folder_id)

    if not os.path.exists(temp_folder):
        logging.info("No attachments for upload")
        return

    upload_uri = "{}/rest/api/content/{}/child/attachment".format(
        url, page_id)

    file_names = [f for f in listdir(
        temp_folder) if isfile(join(temp_folder, f))]

    files = []
    for file in file_names:
        files.append(
            ('file', (file, open(
                '{}/{}'.format(temp_folder, file), 'rb'), 'application/octet-stream'))
        )

    if len(file_names) == 0:
        return

    logging.info("Uploading these {} attachments: {} from {} to page {} on {}".format(
        len(file_names), ", ".join(file_names), temp_folder, page_id, url))

    headers = {
        'X-Atlassian-Token': 'nocheck'
    }

    response = requests.request(
        "POST", upload_uri, auth=HTTPBasicAuth(username, pwd), headers=headers, files=files)

    if not response.status_code == 200:
        raise Exception("Failed to upload attachment {} - {}".format(
            file, page_id), response.text)

    logging.info("Uploaded {} to page {} on {}".format(
        file_names, page_id, url))


def remove_page_attachments(page_id, url, username, pwd):
    """
        Remove a Confluecne page's attachments.
        Note: Use this operation with caution.
    """
    logging.info(
        "Fetching existing attachments to remove from {} ({})".format(page_id, url))

    attachments = get_attachment_list(page_id, url, username, pwd)

    logging.info("Found {} attachments".format(
        len(attachments)))

    if len(attachments) == 0:
        return

    for attachment in attachments:
        logging.info("Deleting attachment {} - {} ({})".format(
            attachment['id'], attachment['title'], url))
        delete_uri = "{}/rest/api/content/{}".format(url, attachment['id'])
        response = requests.request(
            "DELETE", delete_uri, auth=HTTPBasicAuth(username, pwd))
        if not response.status_code == 204:
            raise Exception("Failed to delete attachment {} - {} ({})".format(
                attachment['id'], attachment['title'], url))


def cleanup_temp_files():
    """
        Delete the temp folder
    """
    logging.info("Deleting the temp folder")
    if not os.path.exists('temp'):
        logging.info("No attachments for upload")
        return
    shutil.rmtree('temp')


def get_space_documents_recursively(space_id, url, username, pwd):
    """
        Recursively get list of documents in a space using Confluence v2 API.
    """

    logging.info("Reading space hierarchy: {} from {}".format(space_id, url))

    # Get all pages using v2 API
    pages_uri = "{}/api/v2/pages?limit=250&status=current&space-id={}".format(url, space_id)
    response = requests.request(
        "GET", pages_uri, auth=HTTPBasicAuth(username, pwd))
    if not response.status_code == 200:
        raise Exception("Failed to read pages", response.text)
    data = response.json()['results']

    # init space tree
    tree = Tree()

    # Store pages with missing parents to process later
    pending_pages = []
    
    for page in data:

        # If parent doesn't exist yet, add to pending
        if page['parentId'] is not None and tree.get_node(page['parentId']) is None:
            pending_pages.append(page)
            continue

        # Create node if parent exists
        tree.create_node(page['title'], page['id'], parent=page['parentId'], data=Page(page))
    
    # Process pending pages recursively until all are added
    max_attempts = len(data)
    attempts = 0
    while pending_pages and attempts < max_attempts:
        page = pending_pages.pop(0)

        if tree.get_node(page['parentId']) is not None:
            tree.create_node(page['title'], page['id'], parent=page['parentId'], data=Page(page))
            attempts = 0
        else:
            # Re-add to end of queue if parent still doesn't exist
            pending_pages.append(page)
            attempts += 1

    tree.show(sorting=False)
    
    return tree


def create_space(space_key, space_name, url, username, pwd):
    """
        Create a new space using Confluence v2 API.
    """
    uri = "{}/api/v2/spaces".format(url)

    payload = {
        "name": space_name,
        "key": space_key,
        "description": {
            "value": "Confluence-copier - User: {}".format(username),
            "representation": "plain"
        }
    }

    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json'
    }

    response = requests.request(
        "POST", uri, auth=HTTPBasicAuth(username, pwd), headers=headers, data=json.dumps(payload))

    if not response.status_code == 201:
        raise Exception("Failed to create space {} - {}".format(
            space_name, space_key), response.text)

    logging.info("Created new space key: {}, name: {}".format(
        space_key, space_name))

    return response.json()['id']


def create_page(space_id, parent_id, url, username, pwd, document_name):
    """
        Create new document using Confluence v2 API
    """

    uri = "{}/api/v2/pages".format(url)

    payload = {
        "spaceId": space_id,
        "title": document_name,
        "body": {
            "representation": "storage",
            "value": "Document created using Confluence Copier"
        }
    }

    if parent_id != -1:
        payload['parentId'] = str(parent_id)

    headers = {
        'Content-Type': 'application/json',
        'Accept': 'application/json'
    }

    response = requests.request(
        "POST", uri, auth=HTTPBasicAuth(username, pwd), headers=headers, data=json.dumps(payload))

    if not response.status_code == 200:
        raise Exception("Failed to create document {} in space {} under parent {} in destination Confluence".format(
            document_name, space_id, parent_id if parent_id != -1 else "ROOT"), response.text)

    logging.info("Created new document \"{}\" with id {} under parent {}".format(
        document_name, response.json()['id'], parent_id if parent_id != -1 else "ROOT"))

    return response.json()['id']


def get_document_name(document_id, url, username, password):
    uri = "{}/api/v2/pages/{}".format(url, document_id)
    headers = {
        'Content-Type': 'application/json'
    }

    response = requests.request(
        "GET", uri, auth=HTTPBasicAuth(username, password), headers=headers)

    if not response.status_code == 200:
        raise Exception("Failed to get document name {}".format(
            document_id), response.text)

    return response.json()['title']


@app.command()
def update_page(source_id: Annotated[str, typer.Option(help="Page id in source Confluence.")],
                destination_id: Annotated[str, typer.Option(help="Page id in destination Confluence.")]):
    """
        Update an existing page in destination Confluence with a page from source Confluence
    """
    source_page_details = get_page_details(
        source_id, SOURCE_CONFLUENCE_LINK, SOURCE_CONFLUENCE_USERNAME, SOURCE_CONFLUENCE_API_TOKEN)

    # Download attachments from source page
    download_attachments(source_id, SOURCE_CONFLUENCE_LINK,
                         SOURCE_CONFLUENCE_USERNAME, SOURCE_CONFLUENCE_API_TOKEN)

    # Remove attachments from destination page
    remove_page_attachments(destination_id, DESTINATION_CONFLUENCE_LINK,
                            DESTINATION_CONFLUENCE_USERNAME, DESTINATION_CONFLUENCE_API_TOKEN)

    # # upload previously downloaded attachments to destination page
    upload_attachments(source_id, destination_id, DESTINATION_CONFLUENCE_LINK,
                       DESTINATION_CONFLUENCE_USERNAME, DESTINATION_CONFLUENCE_API_TOKEN)

    # #Update destination page body
    update_page_body(destination_id, source_page_details, DESTINATION_CONFLUENCE_LINK,
                     DESTINATION_CONFLUENCE_USERNAME, DESTINATION_CONFLUENCE_API_TOKEN)

    # Remove previosuly downloaded files from local folder
    cleanup_temp_files()

    logging.info("Update operation completed!")

def get_space_id(space_key, url, username, pwd):
    """
        fetch space id from space key
    """
    logging.info("Reading Space ID of space {} from {}".format(space_key, url))
    uri = "{}/api/v2/spaces?keys={}".format(url, space_key)
    response = requests.request(
        "GET", uri, auth=HTTPBasicAuth(username, pwd))
    if not response.status_code == 200:
        raise Exception("Failed to read space id", response.text)
    return response.json()['results'][0]['id']

def get_homepage_id(space_key, url, username, pwd):
    """
        fetch space homepage id from space key
    """
    logging.info("Reading Home Page ID of space {} from {}".format(space_key, url))
    uri = "{}/api/v2/spaces?keys={}&expand=homepage".format(url, space_key)
    response = requests.request(
        "GET", uri, auth=HTTPBasicAuth(username, pwd))
    if not response.status_code == 200:
        raise Exception("Failed to read space homepage id", response.text)
    return response.json()['results'][0]['homepageId']


@app.command()
def copy_space(source_space_key: Annotated[str, typer.Option(help="Space key in source Confluence.")],
                destination_space_key: Annotated[str, typer.Option(help="Space key in destination Confluence.")],
                destination_new_space_name: Annotated[str, typer.Option(help="New space name in destination Confluence.")]):
    """
        Copy entire space from source Confluence to destination Confluence
    """

    source_space_id = get_space_id(space_key=source_space_key, url=SOURCE_CONFLUENCE_LINK,
                                   username=SOURCE_CONFLUENCE_USERNAME, pwd=SOURCE_CONFLUENCE_API_TOKEN)

    tree = get_space_documents_recursively(
        source_space_id, SOURCE_CONFLUENCE_LINK, SOURCE_CONFLUENCE_USERNAME, SOURCE_CONFLUENCE_API_TOKEN)

    create_space(destination_space_key, destination_new_space_name, DESTINATION_CONFLUENCE_LINK,
                DESTINATION_CONFLUENCE_USERNAME, DESTINATION_CONFLUENCE_API_TOKEN)

    # iterate over tree and create pages
    for node_id in tree.expand_tree(key=lambda n: n.data.page_data.get('position') or 0):
        node = tree.get_node(node_id)
        parent_node = tree.parent(node_id)
        if parent_node is None:
            doc_id = get_homepage_id(destination_space_key, DESTINATION_CONFLUENCE_LINK,
                                     DESTINATION_CONFLUENCE_USERNAME, DESTINATION_CONFLUENCE_API_TOKEN)
            tree[node_id].data.destination_id = doc_id
            update_page(node.identifier, doc_id)
        else:
            dest_doc_id = copy_page(node.identifier, parent_node.data.destination_id, destination_space_key)
            tree[node_id].data.destination_id = dest_doc_id
        

@app.command()
def create_new_page(space_key: Annotated[str, typer.Option(help="Space key in destination Confluence.")],
                    parent_id: Annotated[int, typer.Option(help="Parent document id in destination Confluence. Pass -1 to create new document at root level")],
                    doc_name: Annotated[str, typer.Option(help="New doc name in destination Confluence.")]):
    """
        Create a new page in destination Confluence.
    """
    # get space docs
    # upload space docs one by one including attachments and as new pages with hierarchy

    space_id = get_space_id(space_key=space_key, url=DESTINATION_CONFLUENCE_LINK,
                username=DESTINATION_CONFLUENCE_USERNAME, pwd=DESTINATION_CONFLUENCE_API_TOKEN)

    create_page(space_id, parent_id, DESTINATION_CONFLUENCE_LINK,
                DESTINATION_CONFLUENCE_USERNAME, DESTINATION_CONFLUENCE_API_TOKEN, doc_name)


@app.command()
def copy_page(source_id: Annotated[str, typer.Option(help="Page id in source Confluence.")],
              parent_id: Annotated[int, typer.Option(help="Parent document id in destination Confluence. Pass -1 to create new document at root level")],
              destination_space_key: Annotated[str, typer.Option(help="Space key in destination Confluence.")],
              new_doc_title: Annotated[Optional[str], typer.Option(help="New doc name in destination Confluence.")] = None,
              ):
    """
        Copy page from source Confluence to destination Confluence
    """

    if new_doc_title is None:
        new_doc_title = get_document_name(source_id, SOURCE_CONFLUENCE_LINK,
                                 SOURCE_CONFLUENCE_USERNAME, SOURCE_CONFLUENCE_API_TOKEN)

    logging.info("Copying document {} - {} from {} to {}".format(new_doc_title,
                 source_id, SOURCE_CONFLUENCE_LINK, DESTINATION_CONFLUENCE_LINK))
    
    destination_space_id = get_space_id(space_key=destination_space_key, url=DESTINATION_CONFLUENCE_LINK,
                                       username=DESTINATION_CONFLUENCE_USERNAME, pwd=DESTINATION_CONFLUENCE_API_TOKEN)

    doc_id = create_page(destination_space_id, parent_id, DESTINATION_CONFLUENCE_LINK,
                         DESTINATION_CONFLUENCE_USERNAME, DESTINATION_CONFLUENCE_API_TOKEN, new_doc_title)

    source_page_details = get_page_details(
        source_id, SOURCE_CONFLUENCE_LINK, SOURCE_CONFLUENCE_USERNAME, SOURCE_CONFLUENCE_API_TOKEN)

    # Download attachments from source page
    download_attachments(source_id, SOURCE_CONFLUENCE_LINK,
                         SOURCE_CONFLUENCE_USERNAME, SOURCE_CONFLUENCE_API_TOKEN)

    # # upload previously downloaded attachments to destination page
    upload_attachments(source_id, doc_id, DESTINATION_CONFLUENCE_LINK,
                       DESTINATION_CONFLUENCE_USERNAME, DESTINATION_CONFLUENCE_API_TOKEN)

    # #Update destination page body
    update_page_body(doc_id, source_page_details, DESTINATION_CONFLUENCE_LINK,
                     DESTINATION_CONFLUENCE_USERNAME, DESTINATION_CONFLUENCE_API_TOKEN)

    # Remove previosuly downloaded files from local folder
    cleanup_temp_files()

    logging.info("Copy operation completed!")

    return doc_id

@app.command()
def replace_page(source_id: Annotated[str, typer.Option(help="Page id in source Confluence.")],
                 destination_id: Annotated[str, typer.Option(help="Page id in destination Confluence.")]
                 ):
    """
        Replace an existing page in destination Confluence with a page from source Confluence.
        Note: This operation deletes all existing attachments on the destination page before copying the source page and its attachments.
    """
    source_page_details = get_page_details(
        source_id, SOURCE_CONFLUENCE_LINK, SOURCE_CONFLUENCE_USERNAME, SOURCE_CONFLUENCE_API_TOKEN)

    # Download attachments from source page
    download_attachments(source_id, SOURCE_CONFLUENCE_LINK,
                         SOURCE_CONFLUENCE_USERNAME, SOURCE_CONFLUENCE_API_TOKEN)

    # Remove attachments from destination page
    remove_page_attachments(destination_id, DESTINATION_CONFLUENCE_LINK,
                            DESTINATION_CONFLUENCE_USERNAME, DESTINATION_CONFLUENCE_API_TOKEN)

    # # upload previously downloaded attachments to destination page
    upload_attachments(source_id, destination_id, DESTINATION_CONFLUENCE_LINK,
                       DESTINATION_CONFLUENCE_USERNAME, DESTINATION_CONFLUENCE_API_TOKEN)

    # #Update destination page body
    update_page_body(destination_id, source_page_details, DESTINATION_CONFLUENCE_LINK,
                     DESTINATION_CONFLUENCE_USERNAME, DESTINATION_CONFLUENCE_API_TOKEN)

    # Remove previosuly downloaded files from local folder
    cleanup_temp_files()

    logging.info("Replace operation completed!")

if __name__ == "__main__":
    app()
